# -*- coding: utf-8 -*-

import os
from io import BytesIO

from pikepdf import (
    Array,
    Dictionary,
    Encryption,
    Name,
    ObjectStreamMode,
    Pdf,
    Permissions,
    String,
)
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    NameObject,
    NullObject,
    NumberObject,
    TextStringObject,
)

from PyPDFForm import BlankPage, Fields, PdfWrapper
from PyPDFForm.lib.constants import DA, RADIO, T
from PyPDFForm.lib.patterns import get_widget_key

# chosen by the lookup, then changed: font size 20, red, or the /Helv font
CHOSEN_DA = "/Cour 9 Tf 0 0 1 rg"
OTHER_DA = "/Helv 5 Tf 0 g"
# a flag that no property changes, which a change keeps
OTHER_FLAG = 1 << 22


# Saving and looking up fields
def save(pdf):
    with BytesIO() as f:
        pdf.save(f)
        return f.getvalue()


def get_field(pdf, name):
    # a field of the AcroForm by its name
    return next(
        field for field in pdf.Root.AcroForm.Fields if str(field.get("/T")) == name
    )


def pdf_value(value):
    return String(value) if isinstance(value, str) else value


def with_encryption(
    stream, revision=6, owner="owner", allow=None, user="", aes=None, metadata=None
):
    # anyone can open the PDF unless "user" is a password; by default it
    # doesn't allow printing or copying text. By default, revisions before 4
    # use RC4, and the others AES; revision 4 can use either. The XMP metadata
    # is encrypted by default when AES is used, and pikepdf only allows that
    # with AES
    if allow is None:
        allow = Permissions(extract=False, print_lowres=False, print_highres=False)
    if aes is None:
        aes = revision >= 4
    if metadata is None:
        metadata = aes
    with Pdf.open(BytesIO(stream)) as pdf, BytesIO() as f:
        pdf.save(
            f,
            encryption=Encryption(
                owner=owner,
                user=user,
                R=revision,
                aes=aes,
                metadata=metadata,
                allow=allow,
            ),
            # keeps the XMP metadata stream as it is
            fix_metadata_version=False,
        )
        return f.getvalue()


def with_escaped_encrypt_key(stream):
    # writes the trailer's /Encrypt key as /#45ncrypt, which means the same
    # name; the trailer is last, so the objects keep their offsets
    start = stream.rindex(b"/Encrypt")
    return stream[:start] + b"/#45ncrypt" + stream[start + len(b"/Encrypt") :]


def with_signature(stream):
    # adds a usage rights signature to the catalog, as Adobe Reader extensions
    # do; the spec says that a signature's /Contents is never encrypted
    def change(pdf):
        pdf.Root.Perms = Dictionary(
            UR3=Dictionary(
                Type=Name.Sig,
                Filter=Name("/Adobe.PPKLite"),
                ByteRange=Array([0, 10, 20, 30]),
                Contents=String(bytes(range(32))),
            )
        )

    return edit_pdf(stream, change)


def with_xmp(stream, entries, version=None):
    # sets entries of the XMP metadata, such as {"dc:title": "Title"}; with a
    # version, the header gets that version too
    with Pdf.open(BytesIO(stream)) as pdf, BytesIO() as f:
        with pdf.open_metadata(
            set_pikepdf_as_editor=False, update_docinfo=False
        ) as meta:
            for key, value in entries.items():
                meta[key] = value
        pdf.save(
            f, force_version=version or pdf.pdf_version, fix_metadata_version=False
        )
        return f.getvalue()


def edit_metadata(stream, indirect_names=False, note=None):
    # changes the XMP metadata stream: stores its /Type and /Subtype as
    # objects of their own, or adds a /Note string to its dictionary. pikepdf
    # would rewrite the stream when saving, which undoes both, unless told not
    # to
    with Pdf.open(BytesIO(stream)) as pdf, BytesIO() as f:
        metadata = pdf.Root.Metadata
        if indirect_names:
            metadata.Type = pdf.make_indirect(Name.Metadata)
            metadata.Subtype = pdf.make_indirect(Name.XML)
        if note is not None:
            metadata.Note = String(note)
        pdf.save(f, fix_metadata_version=False)
        return f.getvalue()


def without_identifiers(stream):
    # removes the /ID of the trailer, which is last, keeping the offsets of
    # the objects
    start = stream.rindex(b"/ID")
    end = stream.index(b"]", start) + 1
    return stream[:start] + b" " * (end - start) + stream[end:]


# Versions, catalogs, and actions
def with_extensions(stream, extensions):
    # sets the catalog's /Extensions from plain values: a dict is a
    # dictionary, a list an array, a string a name, and an int a number.
    # pypdf writes it, since qpdf changes Adobe's /BaseVersion to the header's
    def to_object(value):
        if isinstance(value, dict):
            return DictionaryObject(
                {NameObject(key): to_object(each) for key, each in value.items()}
            )
        if isinstance(value, list):
            return ArrayObject([to_object(each) for each in value])
        if isinstance(value, str):
            return NameObject(value)
        return NumberObject(value)

    reader = PdfReader(BytesIO(stream))
    writer = PdfWriter(clone_from=reader)
    writer.pdf_header = reader.pdf_header  # cloning doesn't keep it
    writer.root_object[NameObject("/Extensions")] = to_object(extensions)
    with BytesIO() as f:
        writer.write(f)
        return f.getvalue()


def with_null_acroform(stream):
    # the catalog's /AcroForm is null, which counts as none
    reader = PdfReader(BytesIO(stream))
    writer = PdfWriter(clone_from=reader)
    writer.pdf_header = reader.pdf_header  # cloning doesn't keep it
    writer.root_object[NameObject("/AcroForm")] = NullObject()
    with BytesIO() as f:
        writer.write(f)
        return f.getvalue()


def with_catalog_reference(stream, on_page=False):
    # adds a custom entry that refers to the catalog, on a text annotation or
    # on the page itself
    reader = PdfReader(BytesIO(stream))
    writer = PdfWriter(clone_from=reader)
    writer.pdf_header = reader.pdf_header  # cloning doesn't keep it
    reference = writer.root_object.indirect_reference
    if on_page:
        writer.pages[0][NameObject("/Custom")] = reference
    else:
        annotation = writer._add_object(  # type: ignore # noqa: SLF001
            DictionaryObject(
                {
                    NameObject("/Type"): NameObject("/Annot"),
                    NameObject("/Subtype"): NameObject("/Text"),
                    NameObject("/Rect"): ArrayObject([NumberObject(10)] * 4),
                    NameObject("/Custom"): reference,
                }
            )
        )
        writer.pages[0][NameObject("/Annots")] = ArrayObject([annotation])
    with BytesIO() as f:
        writer.write(f)
        return f.getvalue()


def with_transparent_centered_field(stream, name):
    # centers the field and gives it a normal appearance with constant
    # opacity (1.4), which generated appearances remove for a centered field
    def change(pdf):
        widget = next(each for each in pdf.pages[0].Annots if each.get("/T") == name)
        widget.Q = 1
        appearance = pdf.make_stream(b"/GS1 gs 0 0 10 10 re f")
        appearance.Type = Name.XObject
        appearance.Subtype = Name.Form
        appearance.BBox = [0, 0, 10, 10]
        appearance.Resources = Dictionary(ExtGState=Dictionary(GS1=Dictionary(ca=0.5)))
        widget.AP = Dictionary(N=appearance)

    return edit_pdf(stream, change)


def blank_pdf(version):
    writer = PdfWriter()
    writer.add_blank_page(width=360, height=360)
    writer.pdf_header = f"%PDF-{version}"
    with BytesIO() as f:
        writer.write(f)
        return f.getvalue()


def page_with_content(content, width=612, height=792):
    # one page whose content stream is the given bytes, with Helvetica as /F1
    pdf = Pdf.new()
    pdf.add_blank_page(page_size=(width, height))
    page = pdf.pages[0]
    page.Resources = Dictionary(
        Font=Dictionary(
            F1=Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)
        )
    )
    page.Contents = pdf.make_stream(content)
    return save(pdf)


def pdf_with_catalog_version(header, catalog_version, squiggly_page=None):
    writer = PdfWriter()
    writer.add_blank_page(width=360, height=360)
    writer.add_blank_page(width=360, height=360)
    writer.pdf_header = f"%PDF-{header}"
    writer.root_object[NameObject("/Version")] = catalog_version
    if squiggly_page is not None:
        writer.pages[squiggly_page - 1][NameObject("/Annots")] = ArrayObject(
            [
                writer._add_object(  # type: ignore # noqa: SLF001
                    DictionaryObject(
                        {
                            NameObject("/Type"): NameObject("/Annot"),
                            NameObject("/Subtype"): NameObject("/Squiggly"),
                            NameObject("/Rect"): ArrayObject(
                                [NumberObject(10), NumberObject(10)] * 2
                            ),
                        }
                    )
                )
            ]
        )
    with BytesIO() as f:
        writer.write(f)
        return f.getvalue()


def with_catalog_extras(stream, hidden_in_group=False):
    # adds fields PyPDFForm doesn't list in `widgets`: a field without a widget,
    # which is a root field or, with "hidden_in_group", a kid of "group", an
    # unsupported push button on page 1, a parent of test_2 and test_3, and a
    # calculation order
    with Pdf.open(BytesIO(stream)) as pdf:
        acroform = pdf.Root.AcroForm
        page = pdf.pages[0].obj
        fields = {str(field.T): field for field in acroform.Fields}
        group = pdf.make_indirect(
            Dictionary(
                T=String("group"), Kids=Array([fields["test_2"], fields["test_3"]])
            )
        )
        for name in ("test_2", "test_3"):
            fields[name].Parent = group
        button = pdf.make_indirect(
            Dictionary(
                Type=Name.Annot,
                Subtype=Name.Widget,
                FT=Name.Btn,
                Ff=1 << 16,
                T=String("submit_button"),
                Rect=Array([0, 0, 20, 20]),
                P=page,
            )
        )
        page.Annots.append(button)
        hidden = pdf.make_indirect(
            Dictionary(FT=Name.Tx, T=String("hidden_business_id"), V=String("12345"))
        )
        if hidden_in_group:
            group.Kids.append(hidden)
            hidden.Parent = group
        acroform.Fields = Array(
            [
                field
                for name, field in fields.items()
                if name not in ("test_2", "test_3")
            ]
            + [group, button]
            + ([] if hidden_in_group else [hidden])
        )
        acroform.CO = Array([fields["test"], fields["test_2"], hidden])

        with BytesIO() as f:
            pdf.save(f)
            return f.getvalue()


def with_actions(stream, add):
    # calls add(pdf, fields) on the form from with_catalog_extras, where
    # fields maps the fully qualified name of each field to it
    with Pdf.open(BytesIO(with_catalog_extras(stream))) as pdf:
        fields = {str(field.T): field for field in pdf.Root.AcroForm.Fields}
        fields.update({f"group.{kid.T}": kid for kid in fields["group"].Kids})
        add(pdf, fields)

        with BytesIO() as f:
            pdf.save(f)
            return f.getvalue()


def with_named_targets(stream, *targets):
    # adds a link to the first page for each item, a name or a list of names:
    # a Hide action for a name, and a ResetForm action for a list
    with Pdf.open(BytesIO(stream)) as pdf:
        for each in targets:
            action = (
                Dictionary(S=Name.Hide, T=String(each))
                if isinstance(each, str)
                else Dictionary(
                    S=Name.ResetForm, Fields=Array([String(name) for name in each])
                )
            )
            pdf.pages[0].Annots.append(
                pdf.make_indirect(
                    Dictionary(
                        Type=Name.Annot,
                        Subtype=Name.Link,
                        Rect=[10, 10, 20, 20],
                        A=action,
                    )
                )
            )

        return save(pdf)


def build_action(spec, test):
    # spec is (label, following): "reset" names only test, any other label is
    # the JavaScript of the action, and following is None, a spec, or a list
    label, following = spec
    action = (
        Dictionary(S=Name.ResetForm, Fields=Array([test]))
        if label == "reset"
        else Dictionary(S=Name.JavaScript, JS=String(label))
    )
    if isinstance(following, list):
        action.Next = Array([build_action(each, test) for each in following])
    elif following is not None:
        action.Next = build_action(following, test)
    return action


# Forms across pages
def with_unreadable_catalog_version():
    # a blank page whose catalog /Version is an object that can't be read,
    # while the pages can
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    version = writer._add_object(NameObject("/1.7"))  # type: ignore # noqa: SLF001
    writer.root_object[NameObject("/Version")] = version
    with BytesIO() as f:
        writer.write(f)
        data = f.getvalue()
    start = data.index(f"\n{version.idnum} 0 obj\n".encode()) + len(
        f"\n{version.idnum} 0 obj\n"
    )
    end = data.index(b"endobj", start)
    # the same length, so the cross-reference table still finds every object
    return data[:start] + b"(" * (end - start) + data[end:]


def build_numbered_form(page_count, title=None):
    # each page has the text "PAGE_<n>_TEXT" and a text field "field_<n>" with
    # the value "value <n>"; built with pikepdf, so PyPDFForm doesn't change it
    with Pdf.new() as pdf:
        if title is not None:
            pdf.docinfo.Title = title
        font = pdf.make_indirect(
            Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)
        )
        fields = []
        for number in range(1, page_count + 1):
            page = pdf.add_blank_page()
            page.obj.Resources = Dictionary(Font=Dictionary(Helv=font))
            page.obj.Contents = pdf.make_stream(
                f"BT /Helv 12 Tf 60 740 Td (PAGE_{number}_TEXT) Tj ET".encode()
            )
            field = pdf.make_indirect(
                Dictionary(
                    Type=Name.Annot,
                    Subtype=Name.Widget,
                    FT=Name.Tx,
                    T=String(f"field_{number}"),
                    V=String(f"value {number}"),
                    DA=String("/Helv 12 Tf 0 g"),
                    Rect=[60, 60, 260, 80],
                    P=page.obj,
                )
            )
            page.obj.Annots = Array([field])
            fields.append(field)
        pdf.Root.AcroForm = Dictionary(
            Fields=Array(fields), DR=Dictionary(Font=Dictionary(Helv=font))
        )
        return save(pdf)


def with_indirect_title(stream):
    # the document info's /Title is a separate object that it refers to
    def change(pdf):
        pdf.docinfo.Title = pdf.make_indirect(pdf.docinfo.Title)

    return edit_pdf(stream, change)


def build_cross_page_reset_form():
    # `build_cross_page_form`, with a button on page 1 that resets a field on
    # page 2, so page 1 can't be extracted
    def change(pdf):
        pdf.pages[0].Annots[7].A = Dictionary(
            S=Name.ResetForm, Fields=[pdf.Root.AcroForm.Fields[2]]
        )

    return edit_pdf(build_cross_page_form(), change)


def build_cross_page_form(page_action=True):
    pdf = Pdf.new()
    for _ in range(3):
        pdf.add_blank_page()
    page_1, page_2, page_3 = (page.obj for page in pdf.pages)

    def stream(data, **kwargs):
        return pdf.make_stream(data, **kwargs)

    def appearance(text):
        return stream(
            b"BT /Helv 10 Tf 2 2 Td (" + text + b") Tj ET",
            Type=Name.XObject,
            Subtype=Name.Form,
            BBox=[0, 0, 100, 20],
        )

    def annotate(page, rect, **kwargs):
        annot = pdf.make_indirect(
            Dictionary(Type=Name.Annot, Rect=rect, P=page, **kwargs)
        )
        if "/Annots" not in page:
            page.Annots = pdf.make_indirect([])
        page.Annots.append(annot)
        return annot

    def goto(page):
        return Dictionary(S=Name.GoTo, D=[page, Name.Fit])

    page_1.Contents = stream(b"BT /F1 12 Tf 30 700 Td (KEEP_PAGE_1) Tj ET")
    if page_action:
        page_1.AA = Dictionary(O=goto(page_2))
    page_2.Contents = stream(b"BT /F1 12 Tf 30 700 Td (SECRET_PAGE_2) Tj ET /Im0 Do")
    page_2.Resources = Dictionary(
        XObject=Dictionary(
            Im0=stream(
                b"SECRET_IMAGE",
                Type=Name.XObject,
                Subtype=Name.Image,
                Width=12,
                Height=1,
                ColorSpace=Name.DeviceGray,
                BitsPerComponent=8,
            )
        )
    )

    # A text field with widgets on pages 1 and 2.
    shared = pdf.make_indirect(Dictionary(FT=Name.Tx, T="shared", V="shared_value"))
    shared.Kids = [
        annotate(
            page,
            [10, 10, 110, 30],
            Subtype=Name.Widget,
            Parent=shared,
            AP=Dictionary(N=appearance(text)),
        )
        for page, text in ((page_1, b"shared_value"), (page_2, b"SECRET_SHARED_AP"))
    ]
    # A parent field whose children are on pages 1 and 2.
    person = pdf.make_indirect(Dictionary(T="person"))
    person.Kids = [
        annotate(
            page,
            [10, 50, 110, 70],
            Subtype=Name.Widget,
            FT=Name.Tx,
            T=name,
            V=value,
            Parent=person,
        )
        for page, name, value in (
            (page_1, "name", "KEEP_NAME"),
            (page_2, "address", "SECRET_ADDRESS"),
        )
    ]
    # A parent field whose only child is on page 2.
    contact = pdf.make_indirect(Dictionary(T="contact"))
    contact.Kids = [
        annotate(
            page_2,
            [10, 90, 110, 110],
            Subtype=Name.Widget,
            FT=Name.Tx,
            T="solo",
            V="SECRET_SOLO",
            Parent=contact,
        )
    ]
    # A radio group with buttons on pages 1 and 3.
    radio = pdf.make_indirect(
        Dictionary(FT=Name.Btn, Ff=49152, T="radio", V=Name("/b"))
    )
    radio.Kids = [
        annotate(
            page,
            [10, 130, 20, 140],
            Subtype=Name.Widget,
            Parent=radio,
            AS=Name(state) if selected else Name.Off,
            AP=Dictionary(N=Dictionary({state: appearance(text)})),
        )
        for page, state, text, selected in (
            (page_1, "/a", b"radio_a", False),
            (page_3, "/b", b"SECRET_RADIO_AP", True),
        )
    ]
    note = annotate(page_1, [200, 200, 220, 220], Subtype=Name.Text, Contents="note")
    note.Popup = annotate(page_1, [220, 200, 320, 260], Subtype=Name.Popup, Parent=note)
    buttons = [
        annotate(
            page_1,
            [300, y, 350, y + 20],
            Subtype=Name.Widget,
            FT=Name.Btn,
            Ff=65536,
            T=name,
            **actions,
        )
        for y, name, actions in (
            (
                10,
                "next",
                {"A": Dictionary(S=Name.GoTo, D=pdf.make_indirect([page_2, Name.Fit]))},
            ),
            (50, "last", {"AA": Dictionary(U=goto(page_3), D=goto(page_1))}),
            (90, "top", {"A": goto(page_1)}),
        )
    ]
    annotate(page_1, [400, 10, 450, 30], Subtype=Name.Link, Dest=[page_2, Name.Fit])
    pdf.Root.AcroForm = pdf.make_indirect(
        Dictionary(Fields=[shared, person, contact, radio, *buttons])
    )

    result = BytesIO()
    pdf.save(result)
    return result.getvalue()


# Appearances
def change_widgets(stream, changes):
    # calls the change for a field's name with each page widget of the field
    with Pdf.open(BytesIO(stream)) as pdf:
        for page in pdf.pages:
            for annot in page.get("/Annots", []):
                field = annot if "/T" in annot else annot.get("/Parent", {})
                change = changes.get(str(field.get("/T")))
                if change is not None:
                    change(annot)

        return save(pdf)


def check_without_off_state(annot):
    # the checkbox widget is checked with its on state, renamed /Custom, which
    # is the only state of its normal appearance (/N); the value of a widget
    # that is its own field names it too
    on = next(value for key, value in annot.AP.N.items() if key != "/Off")
    annot.AP.N = Dictionary(Custom=on)
    annot.AS = Name("/Custom")
    if "/T" in annot:
        annot.V = Name("/Custom")


def move_states_into_stream(annot):
    # the widget's appearance (/AP) becomes its /Off appearance stream, which
    # gets the normal appearance (/N) as an entry of its own
    stream = annot.AP.N.Off
    stream.N = annot.AP.N
    annot.AP = stream


def with_option_states(stream, make_states):
    # the second widget on the first page gets the normal appearance (/N)
    # that make_states makes with the PDF, such as an array of states
    with Pdf.open(BytesIO(stream)) as pdf:
        pdf.pages[0].Annots[1].AP.N = make_states(pdf)

        return save(pdf)


# Default appearances
def without_default_appearance(stream, key):
    # neither the field nor the AcroForm default sets a default appearance
    writer = PdfWriter(BytesIO(stream))
    del writer.root_object["/AcroForm"][NameObject(DA)]
    for annot in writer.pages[0]["/Annots"]:
        annot = annot.get_object()
        if annot.get(T) == key:
            del annot[NameObject(DA)]

    with BytesIO() as f:
        writer.write(f)
        return f.getvalue()


def set_default_appearance(stream, name, default_appearance):
    # sets the /DA of a field whose widget has its name
    with Pdf.open(BytesIO(stream)) as pdf:
        for field in pdf.Root.AcroForm.Fields:
            if str(field.get("/T")) == name:
                field.DA = pdf_value(default_appearance)

        return save(pdf)


def add_font_resource(stream, name):
    # adds a font resource with a decoded name, such as "/My Font", to the
    # AcroForm's /DR, as a copy of its first font
    with Pdf.open(BytesIO(stream)) as pdf:
        fonts = pdf.Root.AcroForm.DR.Font
        fonts[Name(name)] = fonts[next(iter(fonts.keys()))]

        return save(pdf)


def edit_pdf(stream, change):
    # calls "change" with the PDF
    with Pdf.open(BytesIO(stream)) as pdf:
        change(pdf)

        return save(pdf)


def rename_font(old, new):
    # for edit_pdf: renames a font of a form, and the fields that use it
    def change(pdf):
        fonts = pdf.Root.AcroForm.DR.Font
        font = fonts[Name(old)]
        del fonts[Name(old)]
        fonts[Name(new)] = font
        for annot in pdf.pages[0].Annots:
            if "/DA" in annot:
                annot.DA = String(str(annot.DA).replace(old, new))

    return change


def with_names_of_same_text(stream, change=None):
    # renames /F1 to /GBK123 and /F2 to /UTF8_1234, calls "change", and then
    # writes both names as bytes that pypdf reads as the same text, which are
    # as long as the names, so the PDF stays valid
    stream = edit_pdf(stream, rename_font("/F1", "/GBK123"))
    stream = edit_pdf(stream, rename_font("/F2", "/UTF8_1234"))
    if change:
        stream = edit_pdf(stream, change)
    return stream.replace(b"/GBK123", b"/#BA#DA").replace(b"/UTF8_1234", b"/#E9#BB#91")


def with_font_name(stream, name):
    # renames /F1 to "name", the bytes of a PDF name, such as b"/F\xba\xda",
    # which pikepdf would write in another way, so it first gets a name that
    # is as long, and the PDF stays valid
    alias = "/" + "A" * (len(name) - 1)
    return edit_pdf(stream, rename_font("/F1", alias)).replace(alias.encode(), name)


def with_raw_names(stream, change, names):
    # calls "change" with the PDF, and then writes each alias in "names", such
    # as "/Alias1", as the bytes of a PDF name, such as b"/F\xba\xdaabc", which
    # pikepdf would write in another way; the PDF is written without
    # compressing streams that aren't, such as those "change" adds, and each
    # alias is as long as its name, so the PDF stays valid
    with Pdf.open(BytesIO(stream)) as pdf:
        change(pdf)
        with BytesIO() as f:
            pdf.save(
                f,
                compress_streams=False,
                object_stream_mode=ObjectStreamMode.disable,
            )
            result = f.getvalue()

    for alias, name in names.items():
        assert len(alias) == len(name)
        result = result.replace(alias.encode(), name)
    return result


def add_free_text(default_appearance, fonts, count=1):
    # for edit_pdf or with_raw_names: adds "count" free text annotations to
    # the first page, which share one /DR with "fonts", the base font of each
    # font by its name, and have "default_appearance" as their /DA if given
    def change(pdf):
        own = pdf.make_indirect(
            Dictionary(
                Font=Dictionary(
                    {
                        name: pdf.make_indirect(
                            Dictionary(
                                Type=Name.Font,
                                Subtype=Name.Type1,
                                BaseFont=Name("/" + base),
                            )
                        )
                        for name, base in fonts.items()
                    }
                )
            )
        )
        for _ in range(count):
            annot = Dictionary(
                Type=Name.Annot,
                Subtype=Name.FreeText,
                Rect=Array([50, 600, 300, 640]),
                Contents=String("note"),
                DR=own,
            )
            if default_appearance is not None:
                annot.DA = String(default_appearance)
            pdf.pages[0].Annots.append(pdf.make_indirect(annot))

    return change


def make_form(pdf, content, resources=None):
    # a form XObject with "content", and "resources" if given
    form = pdf.make_stream(
        content,
        Type=Name.XObject,
        Subtype=Name.Form,
        BBox=Array([0, 0, 100, 100]),
    )
    if resources is not None:
        form.Resources = resources
    return form


def add_content(place, content, make_resources):
    # for edit_pdf: draws "content", which uses the resources that
    # "make_resources" makes for the PDF, in "place" on the first page, such as
    # "form" for a form XObject that the page draws; the page's first
    # annotation is a widget
    def change(pdf):
        page = pdf.pages[0].obj
        resources = make_resources(pdf)
        page_content = b""
        if place in ("page", "inherited"):
            page_content = content
            if place == "inherited":
                pdf.Root.Pages.Resources = resources
                if "/Resources" in page:
                    del page.Resources
            else:
                page.Resources = resources
        elif place == "form-without-resources":
            # it uses the page's resources
            resources.XObject = Dictionary(Fm0=make_form(pdf, content))
            page.Resources = resources
            page_content = b"/Fm0 Do"
        elif place in ("form", "nested-form"):
            form = make_form(pdf, content, resources)
            if place == "nested-form":
                form = make_form(
                    pdf, b"/Fm1 Do", Dictionary(XObject=Dictionary(Fm1=form))
                )
            page.Resources = Dictionary(XObject=Dictionary(Fm0=form))
            page_content = b"/Fm0 Do"
        elif place == "widget":
            page.Annots[0].AP = Dictionary(N=make_form(pdf, content, resources))
        elif place == "down-state":
            page.Annots[0].AP = Dictionary(
                N=make_form(pdf, b""),
                D=Dictionary(On=make_form(pdf, content, resources)),
            )
        elif place == "icon":
            page.Annots[0].MK = Dictionary(I=make_form(pdf, content, resources))
        elif place == "annotation":
            if "/Annots" not in page:
                page.Annots = Array()
            page.Annots.append(
                pdf.make_indirect(
                    Dictionary(
                        Type=Name.Annot,
                        Subtype=Name.Square,
                        Rect=Array([0, 0, 100, 100]),
                        AP=Dictionary(N=make_form(pdf, content, resources)),
                    )
                )
            )
        elif place == "pattern":
            pattern = pdf.make_stream(
                content,
                PatternType=1,
                PaintType=1,
                TilingType=1,
                BBox=Array([0, 0, 100, 100]),
                XStep=100,
                YStep=100,
                Resources=resources,
            )
            page.Resources = Dictionary(Pattern=Dictionary(P0=pattern))
            page_content = b"/Pattern cs /P0 scn 0 0 100 100 re f"
        elif place == "glyph":
            font = Dictionary(
                Type=Name.Font,
                Subtype=Name.Type3,
                FontBBox=Array([0, 0, 100, 100]),
                FontMatrix=Array([0.01, 0, 0, 0.01, 0, 0]),
                CharProcs=Dictionary(a=pdf.make_stream(b"100 0 d0 " + content)),
                Encoding=Dictionary(Differences=Array([97, Name.a])),
                FirstChar=97,
                LastChar=97,
                Widths=Array([100]),
                Resources=resources,
            )
            page.Resources = Dictionary(Font=Dictionary(T0=font))
            page_content = b"BT /T0 12 Tf (a) Tj ET"
        elif place == "soft-mask":
            group = make_form(pdf, content, resources)
            group.Group = Dictionary(S=Name.Transparency)
            mask = Dictionary(S=Name.Luminosity, G=group)
            page.Resources = Dictionary(ExtGState=Dictionary(G0=Dictionary(SMask=mask)))
            page_content = b"/G0 gs 0 0 100 100 re f"
        if page_content:
            page.Contents = pdf.make_stream(page_content)
        elif "/Contents" in page:
            del page.Contents

    return change


def make_resource(kind):
    # a function that makes resources with a resource of "kind", such as
    # "/XObject", named /Alias1 for edit_pdf
    def make(pdf):
        shading = Dictionary(
            ShadingType=2,
            ColorSpace=Name.DeviceRGB,
            Coords=Array([0, 0, 100, 0]),
            Function=Dictionary(
                FunctionType=2,
                Domain=Array([0, 1]),
                C0=Array([1, 0, 0]),
                C1=Array([0, 0, 1]),
                N=1,
            ),
        )
        resource = {
            "/Font": Dictionary(
                Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica
            ),
            "/XObject": pdf.make_stream(
                b"\xff\x00\x00",
                Type=Name.XObject,
                Subtype=Name.Image,
                Width=1,
                Height=1,
                ColorSpace=Name.DeviceRGB,
                BitsPerComponent=8,
            ),
            "/ExtGState": Dictionary(Type=Name.ExtGState, CA=0.5),
            "/ColorSpace": Array(
                [Name.Indexed, Name.DeviceRGB, 0, String(b"\xff\x00\x00")]
            ),
            "/Pattern": Dictionary(PatternType=2, Shading=shading),
            "/Shading": shading,
            "/Properties": Dictionary(Type=Name.OCG, Name=String("layer")),
        }[kind]
        return Dictionary({kind: Dictionary(Alias1=resource)})

    return make


def with_document_default(first_field, font_path, values=None, change=None):
    # a page with "first_field" and a page with a text field, which both use
    # the AcroForm's /DA, "/F1 12 Tf 0 g", with the font at "font_path"
    # registered as /F1; "values" fills the form, and "change" edits it last
    form = PdfWrapper(BlankPage() * 2).bulk_create_fields(
        [first_field, Fields.TextField("text", 2, 100, 100)]
    )
    form.register_font("Bold", font_path)
    if values:
        form.fill(values)

    def edit(pdf):
        pdf.Root.AcroForm.DA = String("/F1 12 Tf 0 g")
        for page in pdf.pages:
            for annot in page.Annots:
                if "/DA" in annot:
                    del annot.DA
        if change:
            change(pdf)

    return edit_pdf(form.read(), edit)


def add_extra_operands(pdf):
    # for edit_pdf: adds an extra "0 0" to the end of the /DA of each widget
    # on the first page
    for annot in pdf.pages[0].Annots:
        annot.DA = String(f"{annot.DA} 0 0")


def use_font(where, text):
    # for edit_pdf: puts the /DA "text" in one place: the first widget's own
    # /DA ("field"), the AcroForm's /DA after removing the widget's
    # ("document"), or the /DA of a new free text note ("note")
    def change(pdf):
        default_appearance = String(text)
        widget = pdf.pages[0].Annots[0]
        if where == "field":
            widget.DA = default_appearance
        elif where == "document":
            del widget.DA
            pdf.Root.AcroForm.DA = default_appearance
        else:
            note = Dictionary(
                Type=Name.Annot,
                Subtype=Name.FreeText,
                Rect=Array([100, 100, 300, 150]),
                Contents=String("note"),
                DA=default_appearance,
            )
            pdf.pages[0].Annots.append(pdf.make_indirect(note))

    return change


def with_null_default_appearance(stream, acroform_null):
    # the field's /DA is null, and the AcroForm's too if acroform_null
    writer = PdfWriter(BytesIO(stream))
    if acroform_null:
        writer.root_object["/AcroForm"][NameObject("/DA")] = NullObject()
    for annot in writer.pages[0]["/Annots"]:
        annot = annot.get_object()
        if annot.get("/T") == "test":
            annot[NameObject("/DA")] = NullObject()

    with BytesIO() as f:
        writer.write(f)
        return f.getvalue()


# Field trees and null entries
def set_parent_entry(stream, name, entry, value):
    # sets the entry on the parent field of a widget without a name
    with Pdf.open(BytesIO(stream)) as pdf:
        for page in pdf.pages:
            for annot in page.get("/Annots", []):
                if "/Parent" in annot and str(annot.Parent.get("/T")) == name:
                    annot.Parent[entry] = pdf_value(value)

        with BytesIO() as f:
            pdf.save(f)
            return f.getvalue()


def set_null_entries(stream, entries):
    # sets entries of widgets, by short name, to null
    writer = PdfWriter(BytesIO(stream))
    for page in writer.pages:
        for annot in page.get("/Annots", []):
            annot = annot.get_object()
            for key in entries.get(get_widget_key(annot, False), ()):
                annot[NameObject(key)] = NullObject()

    with BytesIO() as f:
        writer.write(f)
        return f.getvalue()


def with_null_entry(stream, name, key):
    # sets an entry of the field with this name (/T), at any level, to null
    writer = PdfWriter(BytesIO(stream))
    stack = list(writer.root_object["/AcroForm"]["/Fields"])
    while stack:
        field = stack.pop().get_object()
        if field.get("/T") == name:
            field[NameObject(key)] = NullObject()
        stack.extend(field.get("/Kids", []))
    with BytesIO() as f:
        writer.write(f)
        return f.getvalue()


def group_fields(stream, names, entry, value):
    # make the fields kids of a parent field that sets the entry
    with Pdf.open(BytesIO(stream)) as pdf:
        fields = pdf.Root.AcroForm.Fields
        kids = [field for field in fields if str(field.get("/T")) in names]
        parent = pdf.make_indirect(
            Dictionary(
                {
                    "/T": String("group"),
                    "/Kids": Array(kids),
                    entry: pdf_value(value),
                }
            )
        )
        for kid in kids:
            kid.Parent = parent
        pdf.Root.AcroForm.Fields = Array(
            [field for field in fields if str(field.get("/T")) not in names] + [parent]
        )

        with BytesIO() as f:
            pdf.save(f)
            return f.getvalue()


def nest_fields(stream, values, entry="/DA"):
    # makes "test" and "test_2" kids of "inner", a kid of "outer", and sets the
    # entry of "test", "inner", "outer", or the AcroForm as given, without others
    with Pdf.open(BytesIO(stream)) as pdf:
        fields = pdf.Root.AcroForm.Fields
        kids = [field for field in fields if str(field.get("/T")) in ("test", "test_2")]
        inner = pdf.make_indirect(
            Dictionary({"/T": String("inner"), "/Kids": Array(kids)})
        )
        outer = pdf.make_indirect(
            Dictionary({"/T": String("outer"), "/Kids": Array([inner])})
        )
        inner.Parent = outer
        for kid in kids:
            kid.Parent = inner
            if entry in kid:
                del kid[entry]
        pdf.Root.AcroForm.Fields = Array(
            [field for field in fields if field not in kids] + [outer]
        )
        if entry in pdf.Root.AcroForm:
            del pdf.Root.AcroForm[entry]

        holders = {
            "test": next(kid for kid in kids if str(kid.T) == "test"),
            "inner": inner,
            "outer": outer,
            "/AcroForm": pdf.Root.AcroForm,
        }
        for holder, value in values.items():
            holders[holder][entry] = pdf_value(value)

        return save(pdf)


def put_under_outer(stream, names, entries):
    # makes "outer" the parent of the fields with these names, in this order,
    # and moves the entries from them to "outer"
    with Pdf.open(BytesIO(stream)) as pdf:
        kids = [get_field(pdf, name) for name in names]
        outer = pdf.make_indirect(
            Dictionary({"/T": String("outer"), "/Kids": Array(kids)})
        )
        for entry, value in entries.items():
            for kid in kids:
                if entry in kid:
                    del kid[entry]
            outer[entry] = pdf_value(value)
        for kid in kids:
            kid.Parent = outer
        pdf.Root.AcroForm.Fields = Array(
            [each for each in pdf.Root.AcroForm.Fields if each not in kids] + [outer]
        )

        return save(pdf)


def with_value_above(stream, names, above, own=None):
    # makes "outer", with the value "above", the parent of the fields with
    # these names, which keep the value "own" of their own or inherit "above"
    stream = put_under_outer(stream, names, {"/V": above})
    if own is None:
        return stream

    with Pdf.open(BytesIO(stream)) as pdf:
        for kid in get_field(pdf, "outer").Kids:
            kid.V = pdf_value(own)

        return save(pdf)


def text_fields(names, values=None):
    # a blank page with a text field for each name, one above another, filled
    # with "values"
    pdf = PdfWrapper(BlankPage()).bulk_create_fields(
        [
            Fields.TextField(name=name, page_number=1, x=100, y=100 + 50 * i)
            for i, name in enumerate(names)
        ]
    )
    if values:
        pdf.fill(values)
    return pdf.read()


def under_parents(stream, names, short_name, values=None):
    # the fields with these names get the short name, each below a new parent
    # field with its old name, which "values" can give a value
    values = values or {}
    with Pdf.open(BytesIO(stream)) as pdf:
        moved = [get_field(pdf, name) for name in names]
        parents = []
        for name, field in zip(names, moved, strict=True):
            field.T = String(short_name)
            parent = pdf.make_indirect(
                Dictionary({"/T": String(name), "/Kids": Array([field])})
            )
            if name in values:
                parent.V = pdf_value(values[name])
            field.Parent = parent
            parents.append(parent)
        pdf.Root.AcroForm.Fields = Array(
            [each for each in pdf.Root.AcroForm.Fields if each not in moved] + parents
        )

        return save(pdf)


def below_unnamed_parent(stream, names):
    # the fields with these names become kids of "inner", which is below a
    # field without a name below "outer", so their full names start at "inner"
    stream = put_under_outer(stream, names, {})
    with Pdf.open(BytesIO(stream)) as pdf:
        outer = get_field(pdf, "outer")
        kids = list(outer.Kids)
        inner = pdf.make_indirect(
            Dictionary({"/T": String("inner"), "/Kids": Array(kids)})
        )
        unnamed = pdf.make_indirect(
            Dictionary({"/Kids": Array([inner]), "/Parent": outer})
        )
        inner.Parent = unnamed
        for kid in kids:
            kid.Parent = inner
        outer.Kids = Array([unnamed])

        return save(pdf)


def with_key_in_two_trees(stream):
    # "test" goes below "inner", below a field without a name, below "outer",
    # and "test_3", renamed "test", and "test_2" become kids of a root "inner",
    # so the full name "inner.test" fills two fields in two trees
    stream = below_unnamed_parent(stream, ["test"])
    with Pdf.open(BytesIO(stream)) as pdf:
        kids = [get_field(pdf, "test_3"), get_field(pdf, "test_2")]
        kids[0].T = String("test")
        inner = pdf.make_indirect(
            Dictionary({"/T": String("inner"), "/Kids": Array(kids)})
        )
        for kid in kids:
            kid.Parent = inner
        pdf.Root.AcroForm.Fields = Array(
            [each for each in pdf.Root.AcroForm.Fields if each not in kids] + [inner]
        )

        return save(pdf)


def split_widgets(pdf, field, count=1):
    # the widget merged with the field becomes kids without a name, in its
    # place on its page, which take the field's entries from the field
    widgets = []
    for index in range(count):
        widget = pdf.make_indirect(Dictionary(field))
        for key in ("/T", "/FT", "/Ff", "/V", "/DA", "/Opt", "/Parent", "/Kids"):
            if key in widget:
                del widget[key]
        widget.Parent = field
        if index:
            widget.Rect = Array([10, 10 + 30 * index, 100, 30 + 30 * index])
        widgets.append(widget)
    for key in ("/Type", "/Subtype", "/Rect", "/AP", "/MK", "/P", "/F"):
        if key in field:
            del field[key]
    field.Kids = Array(widgets)
    for page in pdf.pages:
        annots = list(page.get("/Annots", []))
        if field in annots:
            index = annots.index(field)
            page.Annots = Array(annots[:index] + widgets + annots[index + 1 :])

    return widgets


def with_split_widgets(stream, name, count):
    # the field with this name gets this many kid widgets, as split_widgets
    # makes them, so one field has several widgets with its key
    with Pdf.open(BytesIO(stream)) as pdf:
        split_widgets(pdf, get_field(pdf, name), count)
        return save(pdf)


def with_fields_above(stream, entries, holder):
    # the checked widget of "check", which keeps its name but has no /FT or /V
    # of its own, becomes a kid of the button field "group", with the entries,
    # below the field "outer", and neither field is a widget; the parent or
    # grandparent has the value /Yes, or "outer" is the parent of "group" too
    with Pdf.open(BytesIO(stream)) as pdf:
        fields = pdf.Root.AcroForm.Fields
        check = get_field(pdf, "check")
        group = pdf.make_indirect(
            Dictionary(
                {
                    "/T": String("group"),
                    "/FT": Name.Btn,
                    **entries,
                    "/Kids": Array([check]),
                }
            )
        )
        outer = pdf.make_indirect(
            Dictionary({"/T": String("outer"), "/Kids": Array([group])})
        )
        group.Parent = outer
        check.Parent = group
        check.AS = Name.Yes
        del check["/FT"]
        if holder == "cycle":
            outer.Parent = group
        else:
            {"parent": group, "grandparent": outer}[holder].V = Name.Yes
        pdf.Root.AcroForm.Fields = Array(
            [field for field in fields if field != check] + [outer]
        )
        return save(pdf)


def below_unnamed_field(stream, entry, value):
    # "test" and "test_2" are kids of "outer", which sets the entry, and "test"
    # loses its name and gets an unnamed field between it and "outer"
    stream = put_under_outer(stream, ("test", "test_2"), {entry: value})
    with Pdf.open(BytesIO(stream)) as pdf:
        outer = get_field(pdf, "outer")
        test = outer.Kids[0]
        unnamed = pdf.make_indirect(
            Dictionary({"/FT": Name.Tx, "/Kids": Array([test]), "/Parent": outer})
        )
        outer.Kids[0] = unnamed
        test.Parent = unnamed
        del test["/T"]

        return save(pdf)


def with_null_named_widget(stream):
    # "test" becomes a field with a value and a tooltip, and two widgets: the
    # first without a name, and the second with a null one, which ISO 32000-1
    # treats as absent
    widget_entries = ("/Type", "/Subtype", "/Rect", "/F", "/P", "/MK")
    with Pdf.open(BytesIO(stream)) as pdf:
        field = get_field(pdf, "test")
        kids = []
        for name in (None, "null"):
            widget = pdf.make_indirect(
                Dictionary({key: field[key] for key in widget_entries if key in field})
            )
            widget.Parent = field
            if name is not None:
                # replaced with null below, since pikepdf removes null entries
                widget.T = String(name)
            kids.append(widget)
        for key in widget_entries:
            if key in field:
                del field[key]
        field.Kids = Array(kids)
        field.V = String("value")
        field.TU = String("tooltip")
        page = pdf.pages[0]
        page.Annots = Array(
            [
                kids[0] if annot.objgen == field.objgen else annot
                for annot in page.Annots
            ]
            + [kids[1]]
        )
        stream = save(pdf)

    writer = PdfWriter(BytesIO(stream))
    for annot in writer.pages[0]["/Annots"]:
        annot = annot.get_object()
        if annot.get("/T") == "null":
            annot[NameObject("/T")] = NullObject()
    with BytesIO() as f:
        writer.write(f)
        return f.getvalue()


def without_test_name(stream, null):
    # "test" has no name: a null one with "null", which ISO 32000-1 treats as
    # absent, or none; "test_2" is named "null"
    writer = PdfWriter(BytesIO(stream))
    for page in writer.pages:
        for annot in page["/Annots"]:
            annot = annot.get_object()
            if annot.get(T) == "test":
                if null:
                    annot[NameObject(T)] = NullObject()
                else:
                    del annot[NameObject(T)]
            elif annot.get(T) == "test_2":
                annot[NameObject(T)] = TextStringObject("null")
    with BytesIO() as f:
        writer.write(f)
        return f.getvalue()


# Parent cycles
def with_parent_cycle(stream, name):
    # the field's /DA is removed, and its parent is its own parent
    with Pdf.open(BytesIO(stream)) as pdf:
        for field in pdf.Root.AcroForm.Fields:
            if str(field.get("/T")) == name:
                parent = pdf.make_indirect(Dictionary({"/Kids": Array([field])}))
                parent.Parent = parent
                field.Parent = parent
                del field["/DA"]

        return save(pdf)


def with_named_parent_cycle(stream, shape):
    # "test" is moved under a field "a" whose /Parent chain loops back
    with Pdf.open(BytesIO(stream)) as pdf:
        fields = pdf.Root.AcroForm.Fields
        index = next(
            i for i, each in enumerate(fields) if str(each.get("/T")) == "test"
        )
        field = fields[index]
        a = pdf.make_indirect(Dictionary({"/T": String("a"), "/Kids": Array([field])}))
        b = pdf.make_indirect(Dictionary({"/T": String("b"), "/Kids": Array([a])}))
        b.Parent = a
        # "a"'s parent is "b", or the field itself
        a.Parent = field if shape == "field" else b
        if shape in ("unnamed", "listed", "root"):
            del field["/T"]
        if shape == "listed":
            # the AcroForm lists the field instead of its widget
            fields[index] = a
        if shape == "root":
            # the AcroForm lists "b", whose /Parent "a" is its only kid
            fields[index] = b
        field.Parent = a

        return save(pdf)


def with_field_cycle(stream, shape):
    # "test" and "test_2" are in a /Parent cycle
    with Pdf.open(BytesIO(stream)) as pdf:
        test, test_2 = get_field(pdf, "test"), get_field(pdf, "test_2")
        if shape == "group":
            # they are under "group", whose /Parent is "test"
            others = [
                each
                for each in pdf.Root.AcroForm.Fields
                if str(each.get("/T")) not in ("test", "test_2")
            ]
            group = pdf.make_indirect(
                Dictionary({"/T": String("group"), "/Kids": Array([test, test_2])})
            )
            test.Parent = group
            test_2.Parent = group
            group.Parent = test
            pdf.Root.AcroForm.Fields = Array([group, *others])
        elif shape == "three":
            # "test", "test_2", and "test_3" are each the next one's child, as
            # the /Kids also say
            test_3 = get_field(pdf, "test_3")
            test.Parent = test_2
            test_2.Parent = test_3
            test_3.Parent = test
            test_2.Kids = Array([test])
            test_3.Kids = Array([test_2])
            test.Kids = Array([test_3])
        else:
            # each is the other's parent, and both are still listed
            test.Parent = test_2
            test_2.Parent = test
        if shape == "listing":
            # each also lists the other as a kid
            test.Kids = Array([test_2])
            test_2.Kids = Array([test])

        return save(pdf)


def with_radio_group_in_parent_cycle(stream, group, other):
    # the widgets of "check" (page 1) and "check_2" (page 2) become the
    # options of a radio group "a" with these entries, and "a" and "b", which
    # has the other entries, are each other's parent
    with Pdf.open(BytesIO(stream)) as pdf:
        options = [get_field(pdf, "check"), get_field(pdf, "check_2")]
        radio = pdf.make_indirect(
            Dictionary(
                {
                    "/T": String("a"),
                    "/FT": Name.Btn,
                    "/Ff": RADIO,
                    "/Kids": Array(options),
                    **group,
                }
            )
        )
        parent = pdf.make_indirect(
            Dictionary({"/T": String("b"), "/Kids": Array([radio]), **other})
        )
        radio.Parent = parent
        parent.Parent = radio
        for index, option in enumerate(options):
            del option.T
            del option.FT
            option.Parent = radio
            option.AP = Dictionary(
                N=Dictionary({"/Off": option.AP.N.Off, f"/{index}": option.AP.N.Yes})
            )
            option.AS = Name(f"/{index}") if index else Name.Off
        pdf.Root.AcroForm.Fields = Array(
            [
                each
                for each in pdf.Root.AcroForm.Fields
                if str(each.get("/T")) not in ("check", "check_2")
            ]
            + [parent]
        )

        return save(pdf)


# Checkboxes and radio groups
def build_button_group(field_flags, default, on_index, value=None):
    pdf = Pdf.new()
    pdf.add_blank_page()
    page = pdf.pages[0].obj
    appearance = pdf.make_stream(
        b"", Type=Name.XObject, Subtype=Name.Form, BBox=[0, 0, 10, 10]
    )
    field = pdf.make_indirect(
        Dictionary(FT=Name.Btn, Ff=field_flags, T="group", DV=default)
    )
    if value is not None:
        field.V = value
    kids = [
        pdf.make_indirect(
            Dictionary(
                Type=Name.Annot,
                Subtype=Name.Widget,
                Rect=[10 + 20 * index, 10, 20 + 20 * index, 20],
                P=page,
                Parent=field,
                AP=Dictionary(N=Dictionary({state: appearance, "/Off": appearance})),
                AS=Name(state) if index == on_index else Name.Off,
            )
        )
        for index, state in enumerate(("/a", "/b"))
    ]
    field.Kids = kids
    page.Annots = kids
    pdf.Root.AcroForm = Dictionary(Fields=[field])
    stream = BytesIO()
    pdf.save(stream)
    return stream.getvalue()


def set_on_state(widget, state="/Custom"):
    # gives a checkbox widget an on state other than /Yes
    widget.AP.N = Dictionary({"/Off": widget.AP.N.Off, state: widget.AP.N.Yes})


def with_button_parent(stream, shape):
    # "check_2" gets the /Parent "check", a button field that doesn't list it
    with Pdf.open(BytesIO(stream)) as pdf:
        check, check_2 = get_field(pdf, "check"), get_field(pdf, "check_2")
        check_2.Parent = check
        if shape == "unnamed":
            del check_2.T
        elif shape == "cycle":
            # "check" also sets the radio flag, lists "check_2" as a kid, and
            # has "check_2" as its own parent
            check.Parent = check_2
            check.Kids = Array([check_2])
            check.Ff = RADIO

        return save(pdf)


def checkbox_field(stream, states, value):
    # the widgets of "check", and of "check_2" with two states, become kids of
    # a field "check" with the value, and none has a value of its own; a widget
    # is on when the value names its state
    with Pdf.open(BytesIO(stream)) as pdf:
        fields = pdf.Root.AcroForm.Fields
        names = ["check", "check_2"][: len(states)]
        kids = [get_field(pdf, name) for name in names]
        field = pdf.make_indirect(
            Dictionary(
                {
                    "/T": String("check"),
                    "/FT": Name.Btn,
                    "/Ff": 0,
                    "/DV": Name.Off,
                    "/V": Name(value),
                    "/Kids": Array(kids),
                }
            )
        )
        for kid, state in zip(kids, states, strict=True):
            for entry in ("/T", "/FT", "/Ff", "/V"):
                if entry in kid:
                    del kid[entry]
            kid.Parent = field
            set_on_state(kid, state)
            kid.AS = Name(state) if state == value else Name.Off
        pdf.Root.AcroForm.Fields = Array(
            [each for each in fields if each not in kids] + [field]
        )
        return save(pdf)


def name_checkbox_like_radio_group(
    stream,
    position,
    radio_flag_on="field",
    checkbox_state=None,
    selected=None,
    radio_name="group",
):
    # the checkbox "check" and the radio group "outer.group" both get the short
    # name "group", unless the radio group is given another, and the radio
    # group's /DV is /Off; with a checkbox_state, the checkbox's on state is
    # /Custom, and its /AS and /V are checkbox_state, or absent if it is empty,
    # which makes it match no widget type
    with Pdf.open(BytesIO(stream)) as pdf:
        fields = pdf.Root.AcroForm.Fields
        check = get_field(pdf, "check")
        radio = get_field(pdf, "radio_1")
        check.T = String("group")
        radio.T = String(radio_name)
        if checkbox_state is not None:
            set_on_state(check)
            check.Ff = 0
            for entry in ("/AS", "/V"):
                if checkbox_state:
                    check[entry] = Name(checkbox_state)
                elif entry in check:
                    del check[entry]
        outer = pdf.make_indirect(
            Dictionary({"/T": String("outer"), "/Kids": Array([radio])})
        )
        radio.Parent = outer
        if radio_flag_on == "outer":
            outer.Ff = RADIO
            del radio["/Ff"]
        radio.DV = Name.Off
        if selected is not None:
            radio.V = Name(f"/{selected}")
            radio.Kids[selected].AS = Name(f"/{selected}")
        pdf.Root.AcroForm.Fields = Array(
            [field for field in fields if field != radio] + [outer]
        )
        # the checkbox comes before, between, or after the radio group's options
        options = list(radio.Kids)
        others = [
            annot
            for annot in pdf.pages[0].Annots
            if annot != check and annot not in options
        ]
        pdf.pages[0].Annots = Array(
            {
                "first": [check, *options],
                "between": [options[0], check, options[1]],
                "last": [*options, check],
            }[position]
            + others
        )
        return save(pdf)


# CLI input files
def write_invalid_json(tmp_path, content):
    data_path = tmp_path / "invalid.json"
    data_path.write_text(content, encoding="utf-8")
    return str(data_path)


def write_invalid_yaml(tmp_path, content):
    data_path = tmp_path / "invalid.yaml"
    data_path.write_text(content, encoding="utf-8")
    return str(data_path)


# Issue reproductions
def javascript(script):
    return DictionaryObject(
        {
            NameObject("/S"): NameObject("/JavaScript"),
            NameObject("/JS"): TextStringObject(script),
        }
    )


def hide_target_form(issue_pdf_directory, edit=None):
    # saved by PyPDFForm before PPF-2100: the widgets of "shared", one per page
    # at the same rect, are inline, /Kids lists their copies in reverse page
    # order, and a Hide action targets the page 2 copy
    path = os.path.join(issue_pdf_directory, "PPF-2100-hide-target.pdf")
    if edit is None:
        return path

    writer = PdfWriter(clone_from=path)
    for page in writer.pages:
        edit(page["/Annots"][0].get_object())
    with BytesIO() as f:
        writer.write(f)
        return f.getvalue()


def with_notes(stream, titles, first=False):
    # a note on the first page for each title, which is the author shown in
    # its pop-up, and the pop-up, whose /Parent is the note, so both read the
    # title as their key; listed before or after the page's other annotations
    with Pdf.open(BytesIO(stream)) as pdf:
        notes = []
        for index, title in enumerate(titles):
            y = 300 + 30 * index
            note = pdf.make_indirect(
                Dictionary(
                    Type=Name.Annot,
                    Subtype=Name.Text,
                    Rect=Array([300, y, 320, y + 20]),
                    T=String(title),
                )
            )
            note.Popup = pdf.make_indirect(
                Dictionary(
                    Type=Name.Annot,
                    Subtype=Name.Popup,
                    Rect=Array([320, y, 420, y + 60]),
                    Parent=note,
                )
            )
            notes += [note, note.Popup]
        others = list(pdf.pages[0].get("/Annots", []))
        pdf.pages[0].Annots = Array(notes + others if first else others + notes)

        return save(pdf)


def set_flags(widget):
    widget[NameObject("/F")] = NumberObject(4)


def drop_page(widget):
    widget.pop("/P", None)


def drop_page_from_copies(widget):
    # the page widgets and both copies are then equal
    drop_page(widget)
    for kid in widget["/Parent"]["/Kids"]:
        drop_page(kid.get_object())
