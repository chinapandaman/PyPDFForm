import os
import re
import struct
import warnings
import zlib
from datetime import UTC, datetime
from functools import cache, partial
from io import BytesIO

from asn1crypto import algos, cms
from asn1crypto import x509 as asn1_x509
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa
from cryptography.hazmat.primitives.serialization import (
    BestAvailableEncryption,
    Encoding,
    NoEncryption,
    pkcs7,
    pkcs12,
)
from cryptography.utils import CryptographyDeprecationWarning
from cryptography.x509.oid import NameOID
from pikepdf import (
    Array,
    Dictionary,
    Encryption,
    Name,
    ObjectStreamMode,
    Pdf,
    Permissions,
    Stream,
    String,
)
from PIL import Image
from pypdf import PageObject, PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    ByteStringObject,
    DictionaryObject,
    NameObject,
    NullObject,
    NumberObject,
    PdfObject,
    TextStringObject,
)

from PyPDFForm import BlankPage, Fields, PdfWrapper, Widgets
from PyPDFForm._lib.appearance.image_button import build_icon, show_icon
from PyPDFForm._lib.backends.pypdf import adapter as pypdf_adapter
from PyPDFForm._lib.core.pdf_names import (
    DA,
    AcroForm,
    Annot,
    Annots,
    ExtGState,
    Kids,
    Parent,
    Properties,
    Rect,
    Subtype,
    T,
    Type,
)
from PyPDFForm._lib.core.pdf_names import Fields as FieldsConst
from PyPDFForm._lib.model.digital_signature import DigitalSignature
from PyPDFForm._lib.operations.sign import sign_field
from PyPDFForm._lib.pdf.fields.keys import get_widget_key
from PyPDFForm._lib.pdf.fields.types import RADIO

# a name that PDF doesn't define, used as an entry and as an appearance state
CUSTOM = "/Custom"
# content that paints a gray box, as an image button's placeholder does
GRAY_BOX = b"0.5 g 0 0 9 9 re f"
# the name that make_signer certifies unless it is given another
SIGNER = "Jane Roe"


def page_annotations(page: PageObject) -> ArrayObject:
    """Return the annotation array a fixture is expected to have."""
    annotations = page.annotations
    assert annotations is not None
    return annotations


# chosen by the lookup, then changed: font size 20, red, or the /Helv font
CHOSEN_DA = "/Cour 9 Tf 0 0 1 rg"
OTHER_DA = "/Helv 5 Tf 0 g"
# a flag that no property changes, which a change keeps
OTHER_FLAG = 1 << 22
# another, NoExport, for a second dictionary with flags
NO_EXPORT_FLAG = 1 << 2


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
    writer.root_object[NameObject(AcroForm)] = NullObject()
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
        writer.pages[0][NameObject(CUSTOM)] = reference
    else:
        annotation = pypdf_adapter.add_object(
            writer,
            DictionaryObject(
                {
                    NameObject(Type): NameObject(Annot),
                    NameObject(Subtype): NameObject("/Text"),
                    NameObject(Rect): ArrayObject([NumberObject(10)] * 4),
                    NameObject(CUSTOM): reference,
                }
            ),
        )
        writer.pages[0][NameObject(Annots)] = ArrayObject([annotation])
    with BytesIO() as f:
        writer.write(f)
        return f.getvalue()


def with_transparent_centered_field(stream, name):
    # centers the field and gives it a normal appearance with constant
    # opacity (1.4), which generated appearances remove when the centered
    # field is filled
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


def with_field_action(stream, name, trigger):
    # gives the widgets of a field a JavaScript action in /AA, such as a
    # format (/F) or keystroke (/K) action, which can change what it shows
    def change(annot):
        annot.AA = Dictionary(
            {
                trigger: Dictionary(
                    S=Name.JavaScript,
                    JS=String('AFNumber_Format(2, 0, 0, 0, "", true);'),
                )
            }
        )

    return change_widgets(stream, {name: change})


def with_drawing(stream, name, content, value, resources=None):
    # gives the widget of a field a normal appearance that draws the content,
    # with the resources, such as fonts, and the field a value
    def change(pdf):
        widget = get_field(pdf, name)
        x0, y0, x1, y1 = (float(each) for each in widget.Rect)
        drawing = make_form(pdf, content, resources and resources(pdf))
        drawing.BBox = [0, 0, x1 - x0, y1 - y0]
        widget.AP = Dictionary(N=drawing)
        widget.V = String(value)

    return edit_pdf(stream, change)


def with_appearance_states(stream, name, content, value, resources=None):
    # gives the widget of a field a dictionary of states whose /On state,
    # which /AS selects, draws the content with the resources, such as fonts,
    # and whose /Off state draws a border, a down appearance (/D) whose /On
    # state shares the stream of the normal one, and the field a value
    def change(pdf):
        widget = get_field(pdf, name)
        drawing = make_form(pdf, content, resources and resources(pdf))
        off = make_form(pdf, b"0 0 9 9 re S")
        for each in (drawing, off):
            each.BBox = [0, 0, 100, 20]
        widget.AP = Dictionary(
            N=Dictionary(On=drawing, Off=off), D=Dictionary(On=drawing)
        )
        widget.AS = Name.On
        widget.V = String(value)

    return edit_pdf(stream, change)


def with_shared_appearance(stream, name, other, value):
    # gives the widget of another field the normal appearance stream of this
    # one, and the other field a value
    def change(pdf):
        widget = get_field(pdf, other)
        widget.AP = Dictionary(N=get_field(pdf, name).AP.N)
        widget.V = String(value)

    return edit_pdf(stream, change)


def without_appearance(stream, name):
    # removes the appearance of the widget of a field
    def change(pdf):
        del get_field(pdf, name).AP

    return edit_pdf(stream, change)


# Image buttons and drawn images
def drawing_images(form):
    # sets draw_on_page on every image field of the wrapper, so that filling
    # draws each image on its page and removes its field, and returns the
    # wrapper
    for widget in form.widgets.values():
        if isinstance(widget, Widgets.Image):
            widget.draw_on_page = True
    return form


def drawing_signatures(form):
    # sets draw_on_page on every signature field of the wrapper, so that
    # filling draws each image on its page and removes its field, instead of
    # signing it, and returns the wrapper
    for widget in form.widgets.values():
        if isinstance(widget, Widgets.Signature) and not isinstance(
            widget, Widgets.Image
        ):
            widget.draw_on_page = True
    return form


def with_image_icons(stream, images, preserve_aspect_ratio=False):
    # shows an image, a path or its bytes, in each widget of the fields with
    # these short names, "images" by name, with PyPDFForm's image button
    # builder; each image gets one icon, which its widgets share
    writer = pypdf_adapter.field_writer(stream)
    icons = {}
    for page in writer.pages:
        for annot in page.get("/Annots", []):
            widget = annot.get_object()
            name = get_widget_key(widget, False)
            if name not in images:
                continue
            if name not in icons:
                image = images[name]
                if not isinstance(image, bytes):
                    with open(image, "rb") as f:
                        image = f.read()
                icons[name] = build_icon(writer, image)
            show_icon(writer, widget, icons[name], preserve_aspect_ratio)
    return pypdf_adapter.write_pdf(writer)


def with_shared_button(stream, name, other, offset=-100):
    # adds a field, "other", whose widget is a copy of the widget of this
    # one, "offset" points higher on the same page, by default 100 points
    # lower, that shares its appearance dictionary, with an entry that PDF
    # doesn't define, CUSTOM, and its appearance characteristics, /MK, with
    # the fit /IF inside
    def change(pdf):
        widget = get_field(pdf, name)
        widget.MK.IF = pdf.make_indirect(widget.MK.IF)
        widget.MK = pdf.make_indirect(widget.MK)
        widget.AP[CUSTOM] = String("kept")
        widget.AP = pdf.make_indirect(widget.AP)
        copy = Dictionary(dict(widget.items()))
        copy.T = String(other)
        x0, y0, x1, y1 = widget.Rect
        copy.Rect = Array([x0, y0 + offset, x1, y1 + offset])
        copy = pdf.make_indirect(copy)
        copy.P.Annots.append(copy)
        pdf.Root.AcroForm.Fields.append(copy)

    return edit_pdf(stream, change)


# the passes of Adam7 interlacing, as the column and row each starts from and
# the step between its columns and its rows
ADAM7 = (
    (0, 0, 8, 8),
    (4, 0, 8, 8),
    (0, 4, 4, 8),
    (2, 0, 4, 4),
    (0, 2, 2, 4),
    (1, 0, 2, 2),
    (0, 1, 1, 2),
)


def color_key_png(rows, key, depth, interlace=False):
    # a PNG, as samples_png describes, whose pixels are opaque but those of
    # the transparent color "key" (tRNS), without an alpha channel
    return samples_png(rows, depth, key, interlace)


def samples_png(rows, depth, key=None, interlace=False):
    # a grayscale PNG, or an RGB one if its pixels are tuples, with "depth"
    # bits a sample, whose pixels are these rows from the top, with the
    # transparent color "key" (tRNS) unless it is None; each scanline uses
    # the Sub filter, which a decoder that gets the size of a pixel wrong
    # undoes wrong, and "interlace" interlaces it with Adam7
    def get_samples(pixel):
        return pixel if isinstance(pixel, tuple) else (pixel,)

    channels = len(get_samples(rows[0][0]))
    width, height = len(rows[0]), len(rows)
    step = max(1, channels * depth // 8)

    def scanline(pixels):
        samples = [each for pixel in pixels for each in get_samples(pixel)]
        if depth == 16:
            data = b"".join(each.to_bytes(2, "big") for each in samples)
        else:
            bits = "".join(format(each, f"0{depth}b") for each in samples)
            bits += "0" * (-len(bits) % 8)
            data = int(bits, 2).to_bytes(len(bits) // 8, "big")
        return b"\x01" + bytes(
            (each - (data[index - step] if index >= step else 0)) % 256
            for index, each in enumerate(data)
        )

    # without interlacing, the image is one pass of every pixel
    passes = ADAM7 if interlace else ((0, 0, 1, 1),)
    lines = [
        scanline([rows[y][x] for x in range(left, width, across)])
        for left, top, across, down in passes
        if left < width
        for y in range(top, height, down)
    ]
    header = struct.pack(
        ">IIBBBBB", width, height, depth, 2 if channels == 3 else 0, 0, 0, interlace
    )
    transparent = (
        []
        if key is None
        else [_png_chunk(b"tRNS", struct.pack(f">{channels}H", *get_samples(key)))]
    )
    return b"".join(
        [
            b"\x89PNG\r\n\x1a\n",
            _png_chunk(b"IHDR", header),
            *transparent,
            _png_chunk(b"IDAT", zlib.compress(b"".join(lines))),
            _png_chunk(b"IEND", b""),
        ]
    )


def _png_chunk(kind, data):
    return (
        struct.pack(">I", len(data))
        + kind
        + data
        + struct.pack(">I", zlib.crc32(kind + data))
    )


def gray_tiff(rows, depth, big_endian=False, white_is_zero=False):
    # an uncompressed grayscale TIFF with "depth" bits a sample, whose pixels
    # are these rows from the top, in big-endian byte order if "big_endian"
    # and little-endian otherwise, with 0 as white if "white_is_zero" and as
    # black otherwise; samples of fewer than 16 bits are packed from the most
    # significant bit, and each row ends on a byte
    order = ">" if big_endian else "<"
    width, height = len(rows[0]), len(rows)
    data = b"".join(_pack_tiff_row(row, width, depth, order) for row in rows)
    # (tag, whether it is a LONG rather than a SHORT, value): the width, the
    # height, the bits a sample, no compression, what 0 is, where the image
    # data starts, one sample a pixel, one strip of every row, and its length
    entries = [
        (256, False, width),
        (257, False, height),
        (258, False, depth),
        (259, False, 1),
        (262, False, 0 if white_is_zero else 1),
        (273, True, 0),
        (277, False, 1),
        (278, False, height),
        (279, True, len(data)),
    ]
    # the header, the directory and the offset of the next one, which is none
    start = 8 + 2 + 12 * len(entries) + 4
    directory = struct.pack(f"{order}H", len(entries))
    for tag, is_long, value in entries:
        directory += _pack_tiff_entry(
            tag, is_long, start if tag == 273 else value, order
        )
    header = (b"MM\x00*" if big_endian else b"II*\x00") + struct.pack(f"{order}I", 8)
    return header + directory + struct.pack(f"{order}I", 0) + data


def _pack_tiff_row(row, width, depth, order):
    # a row of gray_tiff's samples, "depth" bits each, in the byte order of
    # struct's "order"; samples of fewer than 16 bits are packed from the
    # most significant bit, and the row ends on a byte; a 16-bit row must
    # have "width" samples, the width that the header gives, or struct
    # raises
    if depth == 16:
        return struct.pack(f"{order}{width}H", *row)
    bits = "".join(format(each, f"0{depth}b") for each in row)
    bits += "0" * (-len(bits) % 8)
    return int(bits, 2).to_bytes(len(bits) // 8, "big")


def _pack_tiff_entry(tag, is_long, value, order):
    # a TIFF directory entry with one value, a LONG if "is_long" and a SHORT
    # otherwise, in the byte order of struct's "order"
    entry = struct.pack(f"{order}HHI", tag, 4 if is_long else 3, 1)
    if is_long:
        return entry + struct.pack(f"{order}I", value)
    return entry + struct.pack(f"{order}HH", value, 0)


def palette_key_png(transparency=0):
    # a 2 x 1 palette PNG with a red pixel and a black one. By default the
    # first entry is transparent. Bytes give each entry its own alpha.
    image = Image.new("P", (2, 1))
    image.putpalette([255, 0, 0, 0, 0, 0])
    image.putdata([0, 1])
    with BytesIO() as f:
        image.save(f, format="PNG", transparency=transparency)
        return f.getvalue()


def pixels_png(rows):
    # an RGB PNG whose pixels, rows from the top, are these (r, g, b), or an
    # RGBA PNG if they are (r, g, b, a)
    mode = "RGBA" if len(rows[0][0]) == 4 else "RGB"
    image = Image.new(mode, (len(rows[0]), len(rows)))
    image.putdata([pixel for row in rows for pixel in row])
    with BytesIO() as f:
        image.save(f, format="PNG")
        return f.getvalue()


def with_icon_states(stream, name):
    # gives an image button rollover and down icons, /MK/RI and /MK/IX, that
    # paint a gray box, as a placeholder does
    def change(pdf):
        characteristics = get_field(pdf, name).MK
        characteristics.RI = make_form(pdf, GRAY_BOX)
        characteristics.IX = make_form(pdf, b"0.4 g 0 0 9 9 re f")

    return edit_pdf(stream, change)


def without_icon_use(stream, name):
    # the normal appearance of an image button paints a gray box, and its
    # resources still have the icon
    def change(pdf):
        get_field(pdf, name).AP.N.write(GRAY_BOX)

    return edit_pdf(stream, change)


def with_copied_icon(stream, name):
    # the icon of an image button is a copy of the Form XObject that its
    # normal appearance invokes
    def change(pdf):
        characteristics = get_field(pdf, name).MK
        icon = characteristics.I
        copy = pdf.make_stream(icon.read_bytes())
        for key, value in icon.stream_dict.items():
            if key not in ("/Length", "/Filter", "/DecodeParms"):
                copy[key] = value
        characteristics.I = copy

    return edit_pdf(stream, change)


def with_gray_rollover(stream, name):
    # an image button has a rollover appearance that paints only a gray box,
    # as a placeholder does
    def change(pdf):
        get_field(pdf, name).AP.R = make_form(pdf, GRAY_BOX)

    return edit_pdf(stream, change)


def with_field_entry(stream, name, key, value, inside=()):
    # sets an entry of a field, or of the object that the entries "inside"
    # lead to from the field, such as ("/A",) for its action
    def change(pdf):
        obj = get_field(pdf, name)
        for each in inside:
            obj = obj[each]
        obj[key] = pdf_value(value)

    return edit_pdf(stream, change)


def with_indirect_entry(stream, name, key, value=None, inside=()):
    # an entry of a field, or of the object that the entries "inside" lead to
    # from the field, is an indirect object, with "value" in place of the
    # entry's value if it is given; since pikepdf numbers the objects in the
    # order that it writes them, two PDFs that differ only after the entry
    # store it with the same object number
    def change(pdf):
        obj = get_field(pdf, name)
        for each in inside:
            obj = obj[each]
        obj[key] = pdf.make_indirect(obj[key] if value is None else pdf_value(value))

    return edit_pdf(stream, change)


def without_field_entry(stream, name, key):
    # removes an entry of a field
    def change(pdf):
        del get_field(pdf, name)[key]

    return edit_pdf(stream, change)


def with_appearance_content(stream, name, old, new):
    # replaces the bytes "old" in the normal appearance of a field's widget
    def change(pdf):
        appearance = get_field(pdf, name).AP.N
        content = appearance.read_bytes()
        assert old in content
        appearance.write(content.replace(old, new))

    return edit_pdf(stream, change)


def with_appearance_block_last(stream, name, block):
    # moves the bytes "block" of the normal appearance of a field's widget to
    # its end
    def change(pdf):
        appearance = get_field(pdf, name).AP.N
        content = appearance.read_bytes()
        assert content.count(block) == 1
        appearance.write(content.replace(block, b"") + block)

    return edit_pdf(stream, change)


def with_appended_appearance(stream, name, content):
    # the normal appearance of a field's widget also draws the content at its
    # end
    def change(pdf):
        appearance = get_field(pdf, name).AP.N
        appearance.write(appearance.read_bytes() + content)

    return edit_pdf(stream, change)


def with_wrapped_contents(stream, number, before, after):
    # the first content stream of the page, counted from 1, starts with the
    # bytes "before" and ends with "after"
    def change(pdf):
        contents = pdf.pages[number - 1].Contents
        first = contents if isinstance(contents, Stream) else contents[0]
        first.write(before + first.read_bytes() + after)

    return edit_pdf(stream, change)


def with_renamed_xobject(stream, number, form, old, new):
    # the Form XObject "form" of the page, counted from 1, names the XObject
    # "old" that it paints "new" instead
    def change(pdf):
        drawing = pdf.pages[number - 1].Resources.XObject[form]
        xobjects = drawing.Resources.XObject
        xobjects[new] = xobjects[old]
        del xobjects[old]
        content = drawing.read_bytes()
        assert f"{old} Do".encode() in content
        drawing.write(content.replace(f"{old} Do".encode(), f"{new} Do".encode()))

    return edit_pdf(stream, change)


def with_page_content(stream, number):
    # the page, counted from 1, also paints a box after its content
    def change(pdf):
        pdf.pages[number - 1].contents_add(pdf.make_stream(b"0 0 9 9 re f"))

    return edit_pdf(stream, change)


def with_reversed_contents(stream, number):
    # the page, counted from 1, draws its content streams in reverse order
    def change(pdf):
        page = pdf.pages[number - 1]
        page.Contents = Array(reversed(list(page.Contents)))

    return edit_pdf(stream, change)


def _get_images(pdf, size):
    # the image XObjects of the size, (width, height)
    return [
        obj
        for obj in pdf.objects
        if isinstance(obj, Stream)
        and obj.get(Subtype) == Name.Image
        and (obj.get("/Width"), obj.get("/Height")) == size
    ]


def with_flipped_images(stream, color_space, size):
    # the 8-bit images of the size, (width, height), in the color space,
    # /DeviceRGB or /DeviceGray as soft masks are, are upside down
    components = {"/DeviceRGB": 3, "/DeviceGray": 1}[color_space]

    def change(pdf):
        for obj in _get_images(pdf, size):
            if obj.get("/ColorSpace") == color_space:
                data = obj.read_bytes()
                row = int(obj.Width) * components
                rows = [data[index : index + row] for index in range(0, len(data), row)]
                obj.write(b"".join(reversed(rows)))

    return edit_pdf(stream, change)


def without_soft_masks(stream, size):
    # the images of the size, (width, height), have no soft masks
    def change(pdf):
        for obj in _get_images(pdf, size):
            if "/SMask" in obj:
                del obj.SMask

    return edit_pdf(stream, change)


def _last_contents(page):
    # the last content stream of a page
    contents = page.Contents
    return contents if isinstance(contents, Stream) else contents[-1]


def _add_resource(holder, kind, key, value):
    # adds a resource to the resources of a page or Form XObject
    if "/Resources" not in holder:
        holder.Resources = Dictionary()
    if kind not in holder.Resources:
        holder.Resources[kind] = Dictionary()
    holder.Resources[kind][key] = value


def _make_graphics_state(pdf, parameters, soft_mask):
    # an ExtGState with the parameters, and a soft mask that hides what is
    # painted with it if "soft_mask"
    state = Dictionary(Type=Name.ExtGState)
    for key, value in parameters.items():
        state[key] = value
    if soft_mask:
        # a transparency group of black luminosity, fully transparent
        group = make_form(pdf, b"0 g 0 0 100 100 re f")
        group.Group = Dictionary(S=Name.Transparency, CS=Name.DeviceGray)
        state.SMask = Dictionary(Type=Name.Mask, S=Name.Luminosity, G=group)
    return pdf.make_indirect(state)


def with_appearance_graphics_state(stream, name, parameters, soft_mask=False):
    # the normal appearance of a field's widget sets the parameters, and a
    # soft mask that hides what it paints if "soft_mask", before its content
    def change(pdf):
        appearance = get_field(pdf, name).AP.N
        state = _make_graphics_state(pdf, parameters, soft_mask)
        _add_resource(appearance, ExtGState, "/GSCheck", state)
        appearance.write(b"/GSCheck gs\n" + appearance.read_bytes())

    return edit_pdf(stream, change)


def with_drawing_graphics_state(stream, number, parameters):
    # the last content stream of the page, counted from 1, sets the
    # parameters before its content
    def change(pdf):
        page = pdf.pages[number - 1]
        state = _make_graphics_state(pdf, parameters, soft_mask=False)
        _add_resource(page.obj, ExtGState, "/GSCheck", state)
        last = _last_contents(page)
        last.write(b"/GSCheck gs\n" + last.read_bytes())

    return edit_pdf(stream, change)


def _register_group(pdf, group, shown):
    # registers an indirect optional content group in the catalog, on in the
    # default configuration if "shown" and off otherwise
    if "/OCProperties" not in pdf.Root:
        pdf.Root.OCProperties = Dictionary(OCGs=Array(), D=Dictionary())
    properties = pdf.Root.OCProperties
    properties.OCGs.append(group)
    key = "/ON" if shown else "/OFF"
    if key not in properties.D:
        properties.D[key] = Array()
    properties.D[key].append(group)


def _make_group(pdf, shown, usage=None):
    # a new optional content group, on in the default configuration if
    # "shown" and off otherwise, with the usage dictionary if given
    group = pdf.make_indirect(Dictionary(Type=Name.OCG, Name=String("check")))
    if usage is not None:
        group.Usage = usage
    _register_group(pdf, group, shown)
    return group


def with_registered_groups(stream, number, shown):
    # the optional content groups of the membership dictionaries of the Form
    # XObjects that the page, counted from 1, paints become indirect and are
    # registered in the catalog, on by default if "shown" and off otherwise
    def change(pdf):
        for xobject in pdf.pages[number - 1].Resources.XObject.values():
            membership = xobject.get("/OC")
            if membership is not None:
                group = pdf.make_indirect(membership.OCGs)
                membership.OCGs = group
                xobject.OC = membership
                _register_group(pdf, group, shown)

    return edit_pdf(stream, change)


def with_unused_group(stream):
    # the catalog registers an optional content group that is off by default,
    # which nothing belongs to
    return edit_pdf(stream, hidden_group)


def hidden_group(pdf):
    # a new optional content group that is off by default
    return _make_group(pdf, shown=False)


def shown_group(pdf):
    # a new optional content group that is on by default
    return _make_group(pdf, shown=True)


def all_on_membership(pdf):
    # a new optional content membership dictionary that is visible only when
    # a group that is on and one that is off both are
    groups = Array([shown_group(pdf), hidden_group(pdf)])
    return pdf.make_indirect(Dictionary(Type=Name.OCMD, OCGs=groups, P=Name.AllOn))


def any_on_membership(pdf):
    # a new optional content membership dictionary that is visible when a
    # group that is on or one that is off is
    groups = Array([shown_group(pdf), hidden_group(pdf)])
    return pdf.make_indirect(Dictionary(Type=Name.OCMD, OCGs=groups, P=Name.AnyOn))


def negated_membership(pdf):
    # a new optional content membership dictionary whose visibility
    # expression negates a group that is on
    expression = Array([Name.Not, shown_group(pdf)])
    return pdf.make_indirect(Dictionary(Type=Name.OCMD, VE=expression))


def viewed_off_group(pdf):
    # a new optional content group that is on by default, but that viewing
    # turns off, by its usage for the /View event
    usage = Dictionary(View=Dictionary(ViewState=Name.OFF))
    group = _make_group(pdf, shown=True, usage=usage)
    configuration = pdf.Root.OCProperties.D
    if "/AS" not in configuration:
        configuration.AS = Array()
    configuration.AS.append(
        Dictionary(Event=Name.View, OCGs=Array([group]), Category=Array([Name.View]))
    )
    return group


def with_optional_icon(stream, name, membership):
    # the icon of an image button belongs to the optional content that
    # "membership" makes, a group or a membership dictionary
    def change(pdf):
        get_field(pdf, name).MK.I.OC = membership(pdf)

    return edit_pdf(stream, change)


def with_optional_widget(stream, name, membership):
    # a field's widget belongs to the optional content that "membership"
    # makes, a group or a membership dictionary
    def change(pdf):
        get_field(pdf, name).OC = membership(pdf)

    return edit_pdf(stream, change)


def _get_appearance_form(pdf, name, names):
    # the Form XObject that the normal appearance of a field's widget paints
    # through the XObjects "names", each in the resources of the one before
    form = get_field(pdf, name).AP.N
    for each in names:
        form = form.Resources.XObject[each]
    return form


def with_optional_appearance_form(stream, name, names, membership):
    # the Form XObject that _get_appearance_form finds belongs to the optional
    # content that "membership" makes, a group or a membership dictionary
    def change(pdf):
        _get_appearance_form(pdf, name, names).OC = membership(pdf)

    return edit_pdf(stream, change)


def with_appearance_form_content(stream, name, names, old, new):
    # replaces each match of the regular expression "old", of which there is
    # at least one, with "new" in the content of the Form XObject that
    # _get_appearance_form finds
    def change(pdf):
        form = _get_appearance_form(pdf, name, names)
        content, count = re.subn(old, new, form.read_bytes())
        assert count
        form.write(content)

    return edit_pdf(stream, change)


def with_optional_images(stream, size, membership):
    # the image XObjects of the size, (width, height), belong to the optional
    # content that "membership" makes, a group or a membership dictionary
    def change(pdf):
        optional = membership(pdf)
        for obj in _get_images(pdf, size):
            obj.OC = optional

    return edit_pdf(stream, change)


def with_marked_appearance(stream, name, membership):
    # the content of the normal appearance of a field's widget is marked as
    # the optional content that "membership" makes
    def change(pdf):
        appearance = get_field(pdf, name).AP.N
        _add_resource(appearance, Properties, "/MCCheck", membership(pdf))
        content = appearance.read_bytes()
        appearance.write(b"/OC /MCCheck BDC\n" + content + b"\nEMC\n")

    return edit_pdf(stream, change)


def with_marked_drawing(stream, number, membership):
    # the last content stream of the page, counted from 1, is marked as the
    # optional content that "membership" makes
    def change(pdf):
        page = pdf.pages[number - 1]
        _add_resource(page.obj, Properties, "/MCCheck", membership(pdf))
        last = _last_contents(page)
        last.write(b"/OC /MCCheck BDC\n" + last.read_bytes() + b"\nEMC\n")

    return edit_pdf(stream, change)


def color_resources(pdf):
    # resources with a color space /CS1, which is /DeviceRGB, and a pattern
    # /P1, which shades from red to blue
    shading = Dictionary(
        ShadingType=2,
        ColorSpace=Name.DeviceRGB,
        Coords=[0, 0, 1, 0],
        Function=Dictionary(
            FunctionType=2, Domain=[0, 1], C0=[1, 0, 0], C1=[0, 0, 1], N=1
        ),
    )
    return Dictionary(
        ColorSpace=Dictionary(CS1=Name.DeviceRGB),
        Pattern=Dictionary(
            P1=pdf.make_indirect(Dictionary(PatternType=2, Shading=shading))
        ),
    )


def font_resources(
    subtype=Name.Type1,
    encoding=None,
    base_font=Name.Helvetica,
    widths=None,
    descriptor=None,
):
    # for with_drawing: resources with a font of this subtype, encoding and
    # base font as /F1, its widths from code 32, and a descriptor with these
    # entries
    def resources(pdf):
        font = Dictionary(Type=Name.Font, Subtype=subtype, BaseFont=base_font)
        if encoding is not None:
            font.Encoding = encoding
        if widths is not None:
            font.FirstChar, font.Widths = 32, Array(widths)
        if descriptor is not None:
            font.FontDescriptor = Dictionary(Type=Name.FontDescriptor, **descriptor)
        return Dictionary(Font=Dictionary(F1=pdf.make_indirect(font)))

    return resources


def with_multiline_text(
    stream, name, default_appearance=None, resources=None, **entries
):
    # makes a text field multiline, with this default appearance and its
    # resources, as set_default_appearance sets them, and these entries, such
    # as /Q, on its widget
    def change(pdf):
        field = get_field(pdf, name)
        field.Ff = int(field.get("/Ff", 0)) | 1 << 12
        for key, value in entries.items():
            field[Name("/" + key)] = value

    if default_appearance is not None:
        stream = set_default_appearance(stream, name, default_appearance, resources)
    return edit_pdf(stream, change)


def graphics_state_resources(pdf):
    # for with_drawing: resources with a graphics state that sets a font as
    # /GS1, and one that sets only an opacity as /GS2
    font = Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)
    with_font = Dictionary(Type=Name.ExtGState, Font=[pdf.make_indirect(font), 9])
    return Dictionary(
        ExtGState=Dictionary(GS1=with_font, GS2=Dictionary(Type=Name.ExtGState, CA=0.5))
    )


def with_decorated_text_field(stream, name):
    # adds a text field whose appearance draws a background and a border
    # outside its variable text section
    return (
        PdfWrapper(stream)
        .bulk_create_fields(
            [
                Fields.TextField(
                    name=name,
                    page_number=1,
                    x=100,
                    y=300,
                    width=120,
                    height=30,
                    bg_color=(0.8, 0.9, 1),
                    border_color=(0.1, 0.1, 0.1),
                    border_width=1,
                )
            ]
        )
        .read()
    )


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
        writer.pages[squiggly_page - 1][NameObject(Annots)] = ArrayObject(
            [
                pypdf_adapter.add_object(
                    writer,
                    DictionaryObject(
                        {
                            NameObject(Type): NameObject(Annot),
                            NameObject(Subtype): NameObject("/Squiggly"),
                            NameObject(Rect): ArrayObject(
                                [NumberObject(10), NumberObject(10)] * 2
                            ),
                        }
                    ),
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


# Digital signatures
# the numbers of a signature's /ByteRange, in the PDF's bytes
BYTE_RANGE = re.compile(rb"/ByteRange\s*\[([^\]]*)\]")
# the start and end of a certificate that is valid now
VALID = (datetime(2026, 1, 1, tzinfo=UTC), datetime(2036, 1, 1, tzinfo=UTC))
# a certificate's key usage flags, all off
_NO_USAGE = dict.fromkeys(
    (
        "digital_signature",
        "content_commitment",
        "key_encipherment",
        "data_encipherment",
        "key_agreement",
        "key_cert_sign",
        "crl_sign",
        "encipher_only",
        "decipher_only",
    ),
    False,
)


@cache
def make_signer(name):
    # a 2048-bit RSA key and a self-signed certificate for it with this common
    # name, valid from 2026 to 2036 and for signing only; made in memory once
    # per process and never saved, so no test needs a private key on disk
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(VALID[0])
        .not_valid_after(VALID[1])
        .add_extension(
            x509.KeyUsage(**{**_NO_USAGE, "digital_signature": True}), critical=True
        )
        .sign(key, hashes.SHA256())
    )
    return key, certificate


def get_fingerprint(name):
    # the SHA-256 fingerprint of the certificate that make_signer makes for
    # this common name, as hexadecimal text, as assert_signed_field takes it
    return get_certificate_fingerprint(make_signer(name)[1])


# Digital IDs
# the key usages that make_certificate gives a certificate, by name: digital
# signatures only, nonrepudiation only, encrypting keys only, and none, which
# leaves the extension out
USAGES = {
    "signing": {"digital_signature": True},
    "nonrepudiation": {"content_commitment": True},
    "encryption": {"key_encipherment": True},
    "none": None,
}


@cache
def make_key(kind="rsa", size=2048, label=""):
    # a private key made in memory once per process for each kind, size and
    # label: an RSA key of "size" bits, an elliptic curve key on P-256 or an
    # Ed25519 key; a different label gives a different key
    del label
    if kind == "ec":
        return ec.generate_private_key(ec.SECP256R1())
    if kind == "ed25519":
        return ed25519.Ed25519PrivateKey.generate()
    return rsa.generate_private_key(public_exponent=65537, key_size=size)


def make_certificate(
    key, name, issuer=None, valid=VALID, usage="signing", ca=False, extensions=()
):
    # a certificate of the public key of "key" for this common name, or this
    # x509.Name as its subject, with a positive serial number and the key
    # usage that USAGES names; "issuer", a key and a common name, signs it as
    # that name, or "key" itself does, for a self-signed certificate; a
    # certificate authority's certificate can also sign certificates; the
    # extensions, critical, are added as they are, such as an
    # x509.UnrecognizedExtension with bytes that don't encode what its OID
    # names
    subject = (
        name
        if isinstance(name, x509.Name)
        else x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    )
    signing_key, issuer_subject = key, subject
    if issuer is not None:
        signing_key = issuer[0]
        issuer_subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer[1])])
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer_subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(valid[0])
        .not_valid_after(valid[1])
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
    )
    flags = {"key_cert_sign": True, "crl_sign": True} if ca else USAGES[usage]
    if flags is not None:
        builder = builder.add_extension(
            x509.KeyUsage(**{**_NO_USAGE, **flags}), critical=True
        )
    for extension in extensions:
        builder = builder.add_extension(extension, critical=True)
    algorithm = (
        None if isinstance(signing_key, ed25519.Ed25519PrivateKey) else hashes.SHA256()
    )
    return builder.sign(signing_key, algorithm)


def make_digital_id(key, certificate, others=(), password=None):
    # PKCS#12 data, as in a .p12 file, with the key, its certificate and the
    # other certificates, protected by the password, bytes, or by none
    encryption = (
        NoEncryption() if password is None else BestAvailableEncryption(password)
    )
    return pkcs12.serialize_key_and_certificates(
        b"id", key, certificate, list(others) or None, encryption
    )


# the time make_signed signs at, when make_signer's certificates are valid
SIGNING_TIME = datetime(2026, 12, 28, 20, 5, 9, tzinfo=UTC)


@cache
def make_signed(stream, key="signature", name=SIGNER):
    # signs the empty signature field with this key, as sign_field does, with
    # the digital ID of make_signer's key and certificate for this name
    signature = DigitalSignature(make_digital_id(*make_signer(name)))
    return sign_field(stream, key, signature, when=SIGNING_TIME)


def with_second_signature(stream):
    # the PDF with an empty signature field "second" on page 1, below where
    # build_signature_form puts "signature", for make_batch_signed
    second = Fields.SignatureField("second", 1, 300, 50, width=200, height=60)
    return PdfWrapper(stream).bulk_create_fields([second]).read()


@cache
def make_batch_signed(stream):
    # fills the empty signature fields "signature" and "second", as
    # with_second_signature adds it, with the digital IDs of Jane Roe and
    # John Doe, in that order, in one fill, so the PDF has a revision for
    # each; made once per PDF in each process
    return (
        PdfWrapper(stream)
        .fill(
            {
                "signature": DigitalSignature(make_signer_id(SIGNER)),
                "second": DigitalSignature(make_signer_id("John Doe")),
            }
        )
        .read()
    )


def make_signer_id(name=SIGNER, password=None):
    # the PKCS#12 data of make_signer's key and certificate for this name
    return make_digital_id(*make_signer(name), password=password)


def build_signature_form(*fields, **options):
    # a blank page with a signature field "signature" and these fields
    return PdfWrapper(BlankPage(), **options).bulk_create_fields(
        [Fields.SignatureField("signature", 1, 300, 30, width=200, height=50), *fields]
    )


@cache
def build_look_alike_form():
    # build_signature_form's PDF, with the signature fields "Review\nSignature",
    # with a line break, and "Review\\nSignature", with a backslash and an "n"
    return build_signature_form(
        Fields.SignatureField("Review\nSignature", 1, 50, 100, width=200, height=50),
        Fields.SignatureField("Review\\nSignature", 1, 50, 200, width=200, height=50),
    ).read()


def with_signature_field(stream, name="signature"):
    # adds an empty signature field with this name near the bottom left of
    # the first page
    field = Fields.SignatureField(
        name=name, page_number=1, x=50, y=50, width=200, height=60
    )
    return PdfWrapper(stream).bulk_create_fields([field]).read()


def signature_value(kind=Name.Sig):
    # a signature dictionary of this /Type, such as Name.DocTimeStamp, for
    # the /V of a field; nothing signed it, since finding a signature doesn't
    # check it
    return Dictionary(
        Type=kind,
        Filter=Name("/Adobe.PPKLite"),
        SubFilter=Name("/adbe.pkcs7.detached"),
        ByteRange=Array([0, 10, 20, 30]),
        Contents=String(bytes(32)),
    )


def with_inline_signature(inline_value=True):
    # a page lists a signature field's widget inline, while /Fields lists a
    # copy of it. The copy has a signature as its value, and so does the
    # inline widget unless "inline_value" is false
    def widget(signed=True):
        if not signed:
            return text_widget("signature", FT=NameObject("/Sig"))
        value = DictionaryObject(
            {
                NameObject(Type): NameObject("/Sig"),
                NameObject("/ByteRange"): ArrayObject(
                    NumberObject(each) for each in (0, 10, 20, 30)
                ),
                NameObject("/Contents"): ByteStringObject(bytes(32)),
            }
        )
        return text_widget("signature", FT=NameObject("/Sig"), V=value)

    return with_inline_copies(widget(inline_value), [widget()])


def make_signing_chain():
    # the keys and certificates of a root certificate authority, of an
    # intermediate one that the root issued, and of a signer named Jane Roe
    # that the intermediate issued, by name: "root", "intermediate" and
    # "signer", each a key and its certificate
    root_key = make_key(label="root")
    intermediate_key = make_key(label="intermediate")
    signer_key = make_key()
    return {
        "root": (root_key, make_certificate(root_key, "Root CA", ca=True)),
        "intermediate": (
            intermediate_key,
            make_certificate(
                intermediate_key, "Intermediate CA", (root_key, "Root CA"), ca=True
            ),
        ),
        "signer": (
            signer_key,
            make_certificate(signer_key, SIGNER, (intermediate_key, "Intermediate CA")),
        ),
    }


def get_certificate_fingerprint(certificate):
    # the SHA-256 fingerprint of a certificate's DER, as hexadecimal text, as
    # assert_signed_field and assert_detached_cms take it
    return certificate.fingerprint(hashes.SHA256()).hex()


def _with_changed_tbs(certificate, key, change):
    # the certificate with what "change" changes in the asn1crypto structure
    # of its "to be signed" part, signed again by "key" with SHA-256 and RSA
    # PKCS #1 v1.5, for certificates that cryptography's builder refuses to
    # make; cryptography warns when it loads one whose serial number isn't
    # positive, as with the certificate in PPF-2388.pdf, so that warning is
    # ignored here
    original = asn1_x509.Certificate.load(certificate.public_bytes(Encoding.DER))
    tbs = original["tbs_certificate"].copy()
    change(tbs)
    signature = key.sign(tbs.dump(force=True), padding.PKCS1v15(), hashes.SHA256())
    der = asn1_x509.Certificate(
        {
            "tbs_certificate": tbs,
            "signature_algorithm": original["signature_algorithm"],
            "signature_value": signature,
        }
    ).dump()
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore", "Parsed a serial number", CryptographyDeprecationWarning
        )
        return x509.load_der_x509_certificate(der)


def with_serial_number(certificate, key, serial):
    # the certificate with this serial number, which cryptography's builder
    # accepts only when it is positive, signed again by "key"
    def change(tbs):
        tbs["serial_number"] = serial

    return _with_changed_tbs(certificate, key, change)


def with_version_1(certificate, key):
    # the certificate as version 1, which leaves out its version and can't
    # have extensions, signed again by "key"
    def change(tbs):
        tbs["version"] = "v1"
        del tbs["extensions"]

    return _with_changed_tbs(certificate, key, change)


def with_repeated_extensions(certificate, key):
    # the certificate with each of its extensions twice, which cryptography's
    # builder refuses, signed again by "key"
    def change(tbs):
        tbs["extensions"] = asn1_x509.Extensions([*tbs["extensions"]] * 2)

    return _with_changed_tbs(certificate, key, change)


def _read_byte_range(stream):
    # the match of the only /ByteRange in the PDF's bytes, and its numbers
    (match,) = BYTE_RANGE.finditer(stream)
    return match, [int(each) for each in match[1].split()]


def _write_contents(stream, before, resume, slot):
    # the PDF with the bytes "slot" as the hexadecimal digits of the string
    # from byte "before" to "resume", which has as many digits
    digits = slot.hex().encode()
    assert len(digits) == resume - before - 2
    return stream[: before + 1] + digits + stream[resume - 1 :]


def _with_contents(stream, change):
    # the only signature of the PDF holds what "change" gives for the bytes
    # of its /Contents string, which its /ByteRange skips, and which take as
    # many bytes
    _, (_, before, resume, _) = _read_byte_range(stream)
    slot = bytes.fromhex(stream[before + 1 : resume - 1].decode())
    return _write_contents(stream, before, resume, change(slot))


def with_contents_bytes(stream, index, value):
    # the bytes of the only signature's /Contents string from "index" are
    # the bytes "value"
    return _with_contents(
        stream, lambda slot: slot[:index] + value + slot[index + len(value) :]
    )


def with_flipped_contents_byte(stream, index):
    # the byte at "index" of the only signature's /Contents string has its
    # lowest bit flipped
    return _with_contents(
        stream,
        lambda slot: slot[:index] + bytes([slot[index] ^ 1]) + slot[index + 1 :],
    )


def with_digest_algorithms(stream, algorithms):
    # the CMS object of the only signature lists "algorithms", digest
    # algorithms as asn1crypto names them, such as "md5", as its signers'
    # digest algorithms, which no signature covers; zeros fill the bytes of
    # the /Contents string that it no longer takes
    def change(slot):
        content = cms.ContentInfo.load(slot)
        content["content"]["digest_algorithms"] = cms.DigestAlgorithms(
            [algos.DigestAlgorithm({"algorithm": each}) for each in algorithms]
        )
        der = content.dump(force=True)
        assert len(der) <= len(slot)
        return der.ljust(len(slot), b"\0")

    return _with_contents(stream, change)


def with_changed_byte(stream, index, value):
    # the PDF with the byte at "index" replaced by the bytes "value"
    return stream[:index] + value + stream[index + 1 :]


def with_changed_identifier(stream, end):
    # the PDF with the last hexadecimal digit of the second file identifier
    # in the trailer of the revision that ends at "end" changed, a byte that
    # only this revision and the ones after it cover
    trailer = stream.rindex(b"trailer", 0, end)
    digit = stream.index(b"> ]", trailer) - 1
    return with_changed_byte(stream, digit, b"1" if stream[digit] != ord("1") else b"2")


def with_trailing_bytes(stream, data):
    # the PDF followed by the bytes "data", which no revision has
    return stream + data


def with_rewrite(stream):
    # the PDF as pikepdf writes it again, with the same objects at other
    # places
    return edit_pdf(stream, lambda _: None)


def _with_byte_range(stream, byte_range):
    # the PDF with the four numbers "byte_range" in place of the numbers of
    # its only /ByteRange, padded to the width of the old ones
    match, _ = _read_byte_range(stream)
    numbers = " ".join(str(each) for each in byte_range).encode()
    numbers = numbers.rjust(len(match[1]))
    assert len(numbers) == len(match[1])
    return stream[: match.start(1)] + numbers + stream[match.end(1) :]


def make_builder_signature(data, key, certificate, others=()):
    # the detached CMS object of the data that cryptography's
    # PKCS7SignatureBuilder makes with SHA-256 and RSA PKCS #1 v1.5, which
    # holds the other certificates too, and the time of its own clock
    builder = (
        pkcs7.PKCS7SignatureBuilder()
        .set_data(data)
        .add_signer(certificate, key, hashes.SHA256(), rsa_padding=padding.PKCS1v15())
    )
    for each in others:
        builder = builder.add_certificate(each)
    return builder.sign(
        Encoding.DER,
        [pkcs7.PKCS7Options.DetachedSignature, pkcs7.PKCS7Options.Binary],
    )


def with_resigned(stream, signer, byte_range=None):
    # the only signature of the PDF is signed again by "signer", a common name,
    # with the key and certificate that make_signer makes for it: a detached
    # CMS object with SHA-256 that signs what the /ByteRange covers, followed
    # by zeros, fills the /Contents string that the /ByteRange skips. With
    # "byte_range", four numbers, the /ByteRange first gets those numbers, as
    # _with_byte_range writes them; the /Contents string stays where the old
    # numbers skipped it
    _, (_, before, resume, _) = _read_byte_range(stream)
    if byte_range is not None:
        stream = _with_byte_range(stream, byte_range)
    start, length, offset, rest = _read_byte_range(stream)[1]
    der = make_builder_signature(
        stream[start : start + length] + stream[offset : offset + rest],
        *make_signer(signer),
    )
    size = (resume - before - 2) // 2
    assert len(der) <= size
    return _write_contents(stream, before, resume, der.ljust(size, b"\0"))


def with_resigned_around_contents(stream, signer):
    # the only signature of the PDF, whose /Contents string can be elsewhere
    # than its /ByteRange says, such as after pikepdf writes the PDF again,
    # gets a /ByteRange that covers the whole PDF but that string, and is
    # signed again by "signer" as with_resigned signs it
    (match,) = re.finditer(rb"/Contents\s*(<[0-9A-Fa-f]*>)", stream)
    before, resume = match.span(1)
    byte_range = [0, before, resume, len(stream) - resume]
    return with_resigned(_with_byte_range(stream, byte_range), signer)


def _append_revision(stream, change):
    # the PDF with a revision appended after its bytes, as an incremental
    # update does, that has what "change" changes with pypdf's writer; in
    # incremental mode, pypdf reads the PDF to update from its first argument
    writer = PdfWriter(BytesIO(stream), incremental=True)
    change(writer)
    with BytesIO() as f:
        writer.write(f)
        updated = f.getvalue()
    assert updated.startswith(stream)
    return updated


def with_appended_revision(stream):
    # the PDF with a revision appended that changes its title
    return _append_revision(
        stream, lambda writer: writer.add_metadata({"/Title": "changed"})
    )


def with_renamed_in_revision(stream, name, new_name):
    # the PDF with a revision appended that renames the top-level field
    # "name" to "new_name"
    def change(writer):
        (field,) = (
            each.get_object()
            for each in writer.root_object[AcroForm][NameObject(FieldsConst)]
            if each.get_object().get(T) == name
        )
        field[NameObject(T)] = TextStringObject(new_name)

    return _append_revision(stream, change)


def with_form_entry(stream, key, value):
    # sets an entry of the PDF's AcroForm
    def change(pdf):
        pdf.Root.AcroForm[key] = pdf_value(value)

    return edit_pdf(stream, change)


# Forms across pages
def with_unreadable_catalog_version():
    # a blank page whose catalog /Version is an object that can't be read,
    # while the pages can
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    version = pypdf_adapter.add_object(writer, NameObject("/1.7"))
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


def build_cross_page_reset_chain(length, cycle=False):
    # `build_cross_page_form`, with a button on page 1 whose action starts a
    # chain of this many direct actions, by /Next, of which only the last
    # resets a field on page 2, so page 1 can't be extracted; with cycle, the
    # last /Next is an indirect array that holds that action, so the chain
    # comes back to it
    def change(pdf):
        last = Dictionary(S=Name.ResetForm, Fields=[pdf.Root.AcroForm.Fields[2]])
        if cycle:
            following = pdf.make_indirect(Array([last]))
            following[0].Next = following
            action = following[0]
        else:
            action = last
        for _ in range(length - 1):
            action = Dictionary(S=Name.JavaScript, JS=String(""), Next=action)
        pdf.pages[0].Annots[7].A = action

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
        if Annots not in page:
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


def links_to(pdf, destinations):
    # an /Annots array of indirect links, one above another, whose /Dest are
    # the destinations
    return Array(
        [
            pdf.make_indirect(
                Dictionary(
                    Type=Name.Annot,
                    Subtype=Name.Link,
                    Rect=[30, 30 + 70 * index, 90, 90 + 70 * index],
                    Dest=destination,
                )
            )
            for index, destination in enumerate(destinations)
        ]
    )


def build_named_destination_link(kind, indirect=False):
    # a link on page 1 to page 2 that names its destination "target", as the
    # string of a /Dest or a GoTo /D looked up in the name tree, or as the name
    # of a /Dest looked up in the catalog's /Dests. With indirect, the link's
    # /Subtype, or its action's /S, is a reference.
    pdf = Pdf.new()
    first, second = pdf.add_blank_page(), pdf.add_blank_page()
    destination = Array([second.obj, Name.Fit])
    link = Dictionary(Type=Name.Annot, Subtype=Name.Link, Rect=[30, 30, 90, 90])
    if kind == "name":
        pdf.Root.Dests = pdf.make_indirect(Dictionary(target=destination))
        link.Dest = Name.target
    else:
        names = Array([String("target"), destination])
        pdf.Root.Names = Dictionary(Dests=pdf.make_indirect(Dictionary(Names=names)))
        if kind == "string":
            link.Dest = String("target")
        else:
            link.A = Dictionary(S=Name.GoTo, D=String("target"))
    if indirect and kind == "action":
        link.A.S = pdf.make_indirect(Name.GoTo)
    elif indirect:
        link.Subtype = pdf.make_indirect(Name.Link)
    first.Annots = Array([pdf.make_indirect(link)])
    return save(pdf)


def build_named_destination_bytes():
    # links on page 1 that name "target" by the string (target), whose
    # destination is page 1, and by its UTF-16 form, whose destination is
    # page 2; pypdf decodes both strings to the same text
    pdf = Pdf.new()
    first, second = pdf.add_blank_page(), pdf.add_blank_page()
    narrow = String(b"target")
    wide = String("\ufefftarget".encode("utf-16-be"))
    names = Array(
        [narrow, Array([first.obj, Name.Fit]), wide, Array([second.obj, Name.Fit])]
    )
    pdf.Root.Names = Dictionary(Dests=pdf.make_indirect(Dictionary(Names=names)))
    first.Annots = links_to(pdf, [narrow, wide])
    return save(pdf)


def build_named_destination_tables(indirect=False):
    # links on page 1 that name destinations: "there" (page 2 at an /XYZ view)
    # in the name tree, whose later "there" isn't used; "/here" (page 1) only
    # in the name tree; "elsewhere" (page 2) only in the catalog's /Dests; and
    # "bad", whose only entry isn't a destination. The name tree has a cycle,
    # a kid that isn't a node and a key /here (page 2) that isn't a string,
    # and page 1 opens with a GoTo to "there".
    pdf = Pdf.new()
    first, second = pdf.add_blank_page(), pdf.add_blank_page()
    view = pdf.make_indirect(Array([second.obj, Name.XYZ, 0, 500, 0]))
    leaf = pdf.make_indirect(
        Dictionary(
            Limits=[String("bad"), String("there")],
            Names=[
                String("bad"),
                5,
                Name.here,
                Array([second.obj, Name.Fit]),
                String("here"),
                Array([first.obj, Name.Fit]),
                String("there"),
                Dictionary(D=view),
            ],
        )
    )
    root = pdf.make_indirect(Dictionary())
    later = pdf.make_indirect(
        Dictionary(
            Limits=[String("there"), String("there")],
            Names=[String("there"), Array([first.obj, Name.Fit])],
            Kids=[root],
        )
    )
    root.Kids = [leaf, later, 0]
    pdf.Root.Names = Dictionary(Dests=root)
    pdf.Root.Dests = Dictionary(elsewhere=Array([second.obj, Name.Fit]))
    # with indirect, the opening action's /S is a reference
    kind = pdf.make_indirect(Name.GoTo) if indirect else Name.GoTo
    first.AA = Dictionary(O=Dictionary(S=kind, D=String("there")))
    first.Annots = links_to(
        pdf, [String("there"), Name.here, String("elsewhere"), String("bad")]
    )
    return save(pdf)


# Appearances
def change_widgets(stream, changes):
    # calls the change for a field's name with each page widget of the field
    with Pdf.open(BytesIO(stream)) as pdf:
        for page in pdf.pages:
            for annot in page.get(Annots, []):
                field = annot if "/T" in annot else annot.get(Parent, {})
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
    annot.AS = Name(CUSTOM)
    if "/T" in annot:
        annot.V = Name(CUSTOM)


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
    del writer.root_object[AcroForm][NameObject(DA)]
    for annot in page_annotations(writer.pages[0]):
        annot = annot.get_object()
        if annot.get(T) == key:
            del annot[NameObject(DA)]

    with BytesIO() as f:
        writer.write(f)
        return f.getvalue()


def set_default_appearance(stream, name, default_appearance, resources=None):
    # sets the /DA of a field whose widget has its name, and adds the
    # resources, such as from color_resources, to the form's /DR
    with Pdf.open(BytesIO(stream)) as pdf:
        for field in pdf.Root.AcroForm.Fields:
            if str(field.get("/T")) == name:
                field.DA = pdf_value(default_appearance)
        if resources is not None:
            form_resources = pdf.Root.AcroForm.DR
            for category, entries in resources(pdf).items():
                merged = Dictionary(form_resources.get(category, Dictionary()))
                for key, value in entries.items():
                    merged[key] = value
                form_resources[category] = merged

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
        if place in ("widget", "down-state", "icon", "annotation"):
            _draw_in_annotation(pdf, page, place, content, resources)
            page_content = b""
        elif place in ("pattern", "glyph", "soft-mask"):
            page_content = _draw_in_resource(pdf, page, place, content, resources)
        else:
            page_content = _draw_in_page(pdf, page, place, content, resources)
        if page_content:
            page.Contents = pdf.make_stream(page_content)
        elif "/Contents" in page:
            del page.Contents

    return change


def _draw_in_page(pdf, page, place, content, resources):
    # for add_content: draws in the page or in a form XObject it draws, and
    # gives the page's content, empty for another place
    if place in ("page", "inherited"):
        if place == "inherited":
            pdf.Root.Pages.Resources = resources
            if "/Resources" in page:
                del page.Resources
        else:
            page.Resources = resources
        return content
    if place == "form-without-resources":
        # it uses the page's resources
        resources.XObject = Dictionary(Fm0=make_form(pdf, content))
        page.Resources = resources
        return b"/Fm0 Do"
    if place in ("form", "nested-form"):
        form = make_form(pdf, content, resources)
        if place == "nested-form":
            form = make_form(pdf, b"/Fm1 Do", Dictionary(XObject=Dictionary(Fm1=form)))
        page.Resources = Dictionary(XObject=Dictionary(Fm0=form))
        return b"/Fm0 Do"
    return b""


def _draw_in_annotation(pdf, page, place, content, resources):
    # for add_content: draws in an appearance or icon of the first
    # annotation, or of a new one
    if place == "widget":
        page.Annots[0].AP = Dictionary(N=make_form(pdf, content, resources))
    elif place == "down-state":
        page.Annots[0].AP = Dictionary(
            N=make_form(pdf, b""),
            D=Dictionary(On=make_form(pdf, content, resources)),
        )
    elif place == "icon":
        page.Annots[0].MK = Dictionary(I=make_form(pdf, content, resources))
    elif place == "annotation":
        if Annots not in page:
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


def _draw_in_resource(pdf, page, place, content, resources):
    # for add_content: draws in a tiling pattern, a Type 3 glyph, or a soft
    # mask's group, and gives the page's content that uses it
    if place == "pattern":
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
        return b"/Pattern cs /P0 scn 0 0 100 100 re f"
    if place == "glyph":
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
        return b"BT /T0 12 Tf (a) Tj ET"
    group = make_form(pdf, content, resources)
    group.Group = Dictionary(S=Name.Transparency)
    mask = Dictionary(S=Name.Luminosity, G=group)
    page.Resources = Dictionary(ExtGState=Dictionary(G0=Dictionary(SMask=mask)))
    return b"/G0 gs 0 0 100 100 re f"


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
            ExtGState: Dictionary(Type=Name.ExtGState, CA=0.5),
            "/ColorSpace": Array(
                [Name.Indexed, Name.DeviceRGB, 0, String(b"\xff\x00\x00")]
            ),
            "/Pattern": Dictionary(PatternType=2, Shading=shading),
            "/Shading": shading,
            Properties: Dictionary(Type=Name.OCG, Name=String("layer")),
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
        writer.root_object[AcroForm][NameObject("/DA")] = NullObject()
    for annot in page_annotations(writer.pages[0]):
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
            for annot in page.get(Annots, []):
                if Parent in annot and str(annot.Parent.get("/T")) == name:
                    annot.Parent[entry] = pdf_value(value)

        with BytesIO() as f:
            pdf.save(f)
            return f.getvalue()


def place_kid_widget_entry(stream, name, entry, holder, chosen, other):
    # removes the entry from a widget without a name and from its parent
    # field, then sets "chosen" on the parent ("field"), or "other" on the
    # parent and "chosen" on the widget ("widget"), or neither ("none")
    with Pdf.open(BytesIO(stream)) as pdf:
        for page in pdf.pages:
            for annot in page.get(Annots, []):
                if Parent in annot and str(annot.Parent.get("/T")) == name:
                    _place_entry(annot, entry, holder, chosen, other)
        return save(pdf)


def _place_entry(annot, entry, holder, chosen, other):
    # for place_kid_widget_entry: the entry of one widget and its parent
    for each in (annot, annot.Parent):
        if entry in each:
            del each[entry]
    if holder == "field":
        annot.Parent[entry] = chosen
    elif holder == "widget":
        annot.Parent[entry] = other
        annot[entry] = chosen


def set_null_entries(stream, entries):
    # sets entries of widgets, by short name, to null
    writer = PdfWriter(BytesIO(stream))
    for page in writer.pages:
        for annot in page.get(Annots, []):
            annot = annot.get_object()
            for key in entries.get(get_widget_key(annot, False), ()):
                annot[NameObject(key)] = NullObject()

    with BytesIO() as f:
        writer.write(f)
        return f.getvalue()


def with_null_entry(stream, name, key):
    # sets an entry of the field with this name (/T), at any level, to null
    writer = PdfWriter(BytesIO(stream))
    stack = list(writer.root_object[AcroForm][FieldsConst])
    while stack:
        field = stack.pop().get_object()
        if field.get("/T") == name:
            field[NameObject(key)] = NullObject()
        stack.extend(field.get(Kids, []))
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
                    Kids: Array(kids),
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
            Dictionary({"/T": String("inner"), Kids: Array(kids)})
        )
        outer = pdf.make_indirect(
            Dictionary({"/T": String("outer"), Kids: Array([inner])})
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
            AcroForm: pdf.Root.AcroForm,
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
            Dictionary({"/T": String("outer"), Kids: Array(kids)})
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


def under_named_chain(stream, name, depth):
    # the field with this name goes below a chain of this many new named
    # fields, "level_1" at the top, which the AcroForm lists instead
    with Pdf.open(BytesIO(stream)) as pdf:
        field = get_field(pdf, name)
        child = field
        for level in range(depth, 0, -1):
            parent = pdf.make_indirect(
                Dictionary({"/T": String(f"level_{level}"), Kids: Array([child])})
            )
            child.Parent = parent
            child = parent
        pdf.Root.AcroForm.Fields = Array(
            [each for each in pdf.Root.AcroForm.Fields if each != field] + [child]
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
                Dictionary({"/T": String(name), Kids: Array([field])})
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
    # field without a name below "outer", so their full names in PyPDFForm
    # start at "inner", and their fully qualified names, which leave out the
    # field without a name, at "outer"
    stream = put_under_outer(stream, names, {})
    with Pdf.open(BytesIO(stream)) as pdf:
        outer = get_field(pdf, "outer")
        kids = list(outer.Kids)
        inner = pdf.make_indirect(
            Dictionary({"/T": String("inner"), Kids: Array(kids)})
        )
        unnamed = pdf.make_indirect(Dictionary({Kids: Array([inner]), Parent: outer}))
        inner.Parent = unnamed
        for kid in kids:
            kid.Parent = inner
        outer.Kids = Array([unnamed])

        return save(pdf)


def below_unnamed_parent_cycle(stream, names):
    # as below_unnamed_parent, with the field without a name as its own
    # parent, while the kids of each field are those that have it as parent
    stream = below_unnamed_parent(stream, names)
    with Pdf.open(BytesIO(stream)) as pdf:
        unnamed = get_field(pdf, "outer").Kids[0]
        unnamed.Parent = unnamed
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
            Dictionary({"/T": String("inner"), Kids: Array(kids)})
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
        for key in ("/T", "/FT", "/Ff", "/V", "/DA", "/Opt", Parent, Kids):
            if key in widget:
                del widget[key]
        widget.Parent = field
        if index:
            widget.Rect = Array([10, 10 + 30 * index, 100, 30 + 30 * index])
        widgets.append(widget)
    for key in (Type, Subtype, Rect, "/AP", "/MK", "/P", "/F"):
        if key in field:
            del field[key]
    field.Kids = Array(widgets)
    for page in pdf.pages:
        annots = list(page.get(Annots, []))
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


def with_flagged_kid_widget(stream, name, flags, field_flags=None, unnamed=False):
    # the widget merged with the field with this name, wherever the field is
    # in the tree, becomes a kid, as split_widgets makes it, with these field
    # flags of its own, as in #2423; the field gets "field_flags" when given,
    # and with "unnamed", it loses its name
    def change(pdf):
        field = next(
            annot
            for page in pdf.pages
            for annot in page.get(Annots, [])
            if str(annot.get("/T")) == name
        )
        (widget,) = split_widgets(pdf, field)
        widget.Ff = flags
        if field_flags is not None:
            field.Ff = field_flags
        if unnamed:
            del field["/T"]

    return edit_pdf(stream, change)


def with_unnamed_widget_parent(stream, name):
    # the field with this name gets two kid widgets, as split_widgets makes
    # them, and the second becomes the only kid of a field without a name,
    # which takes its place among the field's kids
    with Pdf.open(BytesIO(stream)) as pdf:
        field = get_field(pdf, name)
        first, second = split_widgets(pdf, field, 2)
        unnamed = pdf.make_indirect(Dictionary({Kids: Array([second]), Parent: field}))
        second.Parent = unnamed
        field.Kids = Array([first, unnamed])
        return save(pdf)


def with_empty_widget_kids(stream, name):
    # the field with this name gets a kid widget, as split_widgets makes it,
    # with an empty /Kids
    with Pdf.open(BytesIO(stream)) as pdf:
        (widget,) = split_widgets(pdf, get_field(pdf, name))
        widget.Kids = Array()
        return save(pdf)


def with_shared_empty_kids(stream, names):
    # the fields with these names, each its own widget, share one indirect
    # empty /Kids
    with Pdf.open(BytesIO(stream)) as pdf:
        empty = pdf.make_indirect(Array())
        for name in names:
            get_field(pdf, name).Kids = empty
        return save(pdf)


def with_unnamed_kid_cycle(stream, name, to_field):
    # the field with this name gets a kid widget, as split_widgets makes it,
    # and a field without a name after it, whose only kid is itself, or the
    # field if to_field
    with Pdf.open(BytesIO(stream)) as pdf:
        field = get_field(pdf, name)
        (widget,) = split_widgets(pdf, field)
        unnamed = pdf.make_indirect(Dictionary({Parent: field}))
        unnamed.Kids = Array([field if to_field else unnamed])
        field.Kids = Array([widget, unnamed])
        return save(pdf)


def with_kids_array_cycle(stream, name):
    # the field with this name gets a kid widget, as split_widgets makes it,
    # in an indirect /Kids that ends with a direct field without a name, whose
    # /Kids is that same array; pypdf writes it, since qpdf doesn't finish
    # writing a field with this /Kids
    writer = PdfWriter(BytesIO(with_split_widgets(stream, name, 1)))
    for field in writer.root_object[AcroForm][FieldsConst]:
        field = field.get_object()
        if field.get("/T") == name:
            kids = ArrayObject(field[Kids])
            reference = pypdf_adapter.add_object(writer, kids)
            kids.append(DictionaryObject({NameObject(Kids): reference}))
            field[NameObject(Kids)] = reference

    with BytesIO() as f:
        writer.write(f)
        return f.getvalue()


def with_nested_unnamed_kids(stream, name, depth):
    # the field with this name gets a kid widget, as split_widgets makes it,
    # inside this many nested direct fields without a name
    with Pdf.open(BytesIO(stream)) as pdf:
        field = get_field(pdf, name)
        (kid,) = split_widgets(pdf, field)
        for _ in range(depth):
            kid = Dictionary({Kids: Array([kid])})
        field.Kids = Array([kid])
        return save(pdf)


def with_repeated_widget(stream, name, offset, size=None):
    # the field with this name gets two kid widgets, as split_widgets makes
    # them, the second "offset" points above the first, with the same size or
    # "size", (width, height), so one field has two widgets with its key
    with Pdf.open(BytesIO(stream)) as pdf:
        first, second = split_widgets(pdf, get_field(pdf, name), 2)
        x0, y0, x1, y1 = (float(each) for each in first.Rect)
        x1, y1 = (x1, y1) if size is None else (x0 + size[0], y0 + size[1])
        second.Rect = Array([x0, y0 + offset, x1, y1 + offset])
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
                    Kids: Array([check]),
                }
            )
        )
        outer = pdf.make_indirect(
            Dictionary({"/T": String("outer"), Kids: Array([group])})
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
            Dictionary({"/FT": Name.Tx, Kids: Array([test]), Parent: outer})
        )
        outer.Kids[0] = unnamed
        test.Parent = unnamed
        del test["/T"]

        return save(pdf)


def with_null_named_widget(stream):
    # "test" becomes a field with a value and a tooltip, and two widgets: the
    # first without a name, and the second with a null one, which ISO 32000-1
    # treats as absent
    widget_entries = (Type, Subtype, Rect, "/F", "/P", "/MK")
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
    for annot in page_annotations(writer.pages[0]):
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
        for annot in page_annotations(page):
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
def with_parent_cycle(stream, name, own_kid=False):
    # the field's /DA is removed, and its parent is its own parent
    with Pdf.open(BytesIO(stream)) as pdf:
        for field in pdf.Root.AcroForm.Fields:
            if str(field.get("/T")) == name:
                parent = pdf.make_indirect(Dictionary({Kids: Array([field])}))
                parent.Parent = parent
                field.Parent = parent
                del field["/DA"]
                if own_kid:
                    # and its own kid, so the cycle survives qpdf 12.4.4, which
                    # removes the /Parent of a field in /Fields when that
                    # parent doesn't list the field in its /Kids
                    parent.Kids.append(parent)

        return save(pdf)


def with_named_parent_cycle(stream, shape):
    # "test" is moved under a field "a" whose /Parent chain loops back
    with Pdf.open(BytesIO(stream)) as pdf:
        fields = pdf.Root.AcroForm.Fields
        index = next(
            i for i, each in enumerate(fields) if str(each.get("/T")) == "test"
        )
        field = fields[index]
        a = pdf.make_indirect(Dictionary({"/T": String("a"), Kids: Array([field])}))
        b = pdf.make_indirect(Dictionary({"/T": String("b"), Kids: Array([a])}))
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
                Dictionary({"/T": String("group"), Kids: Array([test, test_2])})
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
                    Kids: Array(options),
                    **group,
                }
            )
        )
        parent = pdf.make_indirect(
            Dictionary({"/T": String("b"), Kids: Array([radio]), **other})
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


def set_on_state(widget, state=CUSTOM):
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
                    Kids: Array(kids),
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
            Dictionary({"/T": String("outer"), Kids: Array([radio])})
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
        edit(page[Annots][0].get_object())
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
        others = list(pdf.pages[0].get(Annots, []))
        pdf.pages[0].Annots = Array(notes + others if first else others + notes)

        return save(pdf)


def set_flags(widget):
    widget[NameObject("/F")] = NumberObject(4)


def drop_page(widget):
    widget.pop("/P", None)


def drop_page_from_copies(widget):
    # the page widgets and both copies are then equal
    drop_page(widget)
    for kid in widget[Parent][Kids]:
        drop_page(kid.get_object())


# Inline widgets and the copies of them in the field tree
def text_widget(name=None, value=None, rect=(0, 0, 10, 10), **entries):
    # a text field's widget annotation, which a page can list inline or the
    # field tree as a copy; "entries" adds others, by their key without "/"
    widget = DictionaryObject(
        {
            NameObject(Type): NameObject(Annot),
            NameObject(Subtype): NameObject("/Widget"),
            NameObject("/FT"): NameObject("/Tx"),
            NameObject(Rect): ArrayObject(
                each if isinstance(each, PdfObject) else NumberObject(each)
                for each in rect
            ),
        }
    )
    if name is not None:
        widget[NameObject(T)] = (
            name if isinstance(name, PdfObject) else TextStringObject(name)
        )
    if value is not None:
        widget[NameObject("/V")] = TextStringObject(value)
    for key, each in entries.items():
        widget[NameObject(f"/{key}")] = each
    return widget


def field_node(name, kids, **entries):
    # a parent field, which a widget can have inline in its /Parent
    node = DictionaryObject(
        {NameObject(T): name if isinstance(name, PdfObject) else TextStringObject(name)}
    )
    node[NameObject(Kids)] = kids
    for key, each in entries.items():
        node[NameObject(f"/{key}")] = each
    return node


def write_inline_form(make):
    # a one-page form whose /Annots and /Fields "make" gives, as a function of
    # add_object, which makes an object indirect
    writer = PdfWriter()
    page = writer.add_blank_page(200, 200)
    annots, fields = make(partial(pypdf_adapter.add_object, writer))
    page[NameObject(Annots)] = ArrayObject(annots)
    writer.root_object[NameObject(AcroForm)] = DictionaryObject(
        {NameObject(FieldsConst): ArrayObject(fields)}
    )
    with BytesIO() as f:
        writer.write(f)
        return f.getvalue()


def build_inline_widgets(count, shape):
    # a page that lists "count" text widgets inline:
    # - "repeated": named "f", while /Fields lists another widget named "f",
    #   with the same /Rect and on no page, "count" times
    # - "shared_kids": each with an inline parent named "p", and the parents
    #   share one /Kids array, which lists a widget like that "count" times
    # - "copies": named "f0", "f1", and so on, with an older copy of each in
    #   /Fields
    # - "same_name_parents": each with its own inline parent named "p" and an
    #   empty /Kids, and then a widget named "last" with an older copy in
    #   /Fields
    # - "long_arrays": named "f", with an /X of 2,000 nulls, while /Fields
    #   lists "count" widgets like that whose /X ends with a 0 instead
    # - "long_rects": named 5, which isn't indexed, with a /Rect of 1,000
    #   strings "0", while /Fields lists "count" widgets like that with a /V
    # - "shared_field": each at its own /Rect, with the same indirect parent
    #   named "name", whose /Kids lists a copy of each
    # - "long_copies": like "copies", with a /V of 64,000 characters
    def make(add_object):
        if shape == "repeated":
            return (
                [text_widget("f") for _ in range(count)],
                [add_object(text_widget("f"))] * count,
            )
        if shape == "shared_kids":
            kids = add_object(ArrayObject([add_object(text_widget("f"))] * count))
            return [
                text_widget("f", Parent=field_node("p", kids)) for _ in range(count)
            ], []
        if shape in {"copies", "long_copies"}:
            text = "a" * 64_000 if shape == "long_copies" else ""
            return [text_widget(f"f{index}", f"{text}new") for index in range(count)], [
                add_object(text_widget(f"f{index}", f"{text}old"))
                for index in range(count)
            ]
        if shape == "long_arrays":
            return [
                text_widget("f", X=ArrayObject([NullObject()] * 2000))
                for _ in range(count)
            ], [
                add_object(
                    text_widget(
                        "f", X=ArrayObject([*[NullObject()] * 1999, NumberObject(0)])
                    )
                )
                for _ in range(count)
            ]
        if shape == "shared_field":
            parent = add_object(field_node("name", ArrayObject()))
            rects = [(index, 0, index + 1, 10) for index in range(count)]
            parent.get_object()[NameObject(Kids)] = ArrayObject(
                add_object(text_widget(rect=rect, Parent=parent)) for rect in rects
            )
            return [text_widget(rect=rect, Parent=parent) for rect in rects], [parent]
        if shape == "long_rects":
            rect = [TextStringObject("0")] * 1000
            return [text_widget(NumberObject(5), rect=rect) for _ in range(count)], [
                add_object(text_widget(NumberObject(5), "old", rect=rect))
                for _ in range(count)
            ]
        return [
            *(text_widget(Parent=field_node("p", ArrayObject())) for _ in range(count)),
            text_widget("last", "new"),
        ], [add_object(text_widget("last", "old"))]

    return write_inline_form(make)


def with_inline_copies(widget, copies, direct=()):
    # a page that lists "widget" inline, while /Fields lists the "direct"
    # entries as they are and then the "copies" as indirect objects
    return write_inline_form(
        lambda add_object: (
            [widget],
            [*direct, *(add_object(copy) for copy in copies)],
        )
    )


def with_parent_that_is_widget(shape):
    # a parent field named "x" is also a widget annotation, which is
    # malformed. The page lists inline, in order, a widget named "x" at
    # [1 1 2 2], a widget whose inline parent is "x" at [5 5 20 20], and a
    # widget named "x" at [5 5 20 20]:
    # - "merged": /Fields lists a copy of "x" at [0 0 10 10], whose /Kids
    #   lists the copy of the second widget. The inline "x" has an inline
    #   parent named "outer", whose /Kids lists the copy of "x" too
    # - "added": /Fields is empty, and the inline "x" has an empty /Kids
    def make(add_object):
        second = text_widget()
        if shape == "merged":
            copy = add_object(text_widget())
            fields = [
                add_object(
                    text_widget("x", rect=(0, 0, 10, 10), Kids=ArrayObject([copy]))
                )
            ]
            parent = text_widget(
                "x",
                rect=(5, 5, 20, 20),
                Kids=ArrayObject([copy]),
                Parent=field_node("outer", ArrayObject(fields)),
            )
        else:
            fields = []
            parent = text_widget("x", rect=(5, 5, 20, 20), Kids=ArrayObject())
        second[NameObject(Parent)] = parent
        return [
            text_widget("x", rect=(1, 1, 2, 2)),
            second,
            text_widget("x", rect=(5, 5, 20, 20)),
        ], fields

    return write_inline_form(make)


def with_inline_parent(name):
    # a page lists a widget inline, whose inline parent named "name" lists the
    # widget's copy in /Kids, while /Fields lists a copy of the parent
    def make(add_object):
        kids = ArrayObject([add_object(text_widget())])
        return [text_widget(Parent=field_node(name, kids))], [
            add_object(field_node(name, kids))
        ]

    return write_inline_form(make)


def with_rebuilt_groups(count):
    # a parent field named "x" is also a widget annotation, which is malformed,
    # and /Fields lists it, "count" other widgets named "x", each at its own
    # /Rect, and two widgets named "x" at [1 1 2 2], with the values "a" and
    # "b". The page lists inline "count" times a widget named "x" at [1 1 2 2]
    # without a value and a widget whose inline parent is named "x", and lists
    # that widget's copy in /Kids, as "x" does. Then it lists a widget like
    # each of the others in /Fields, and like each of the two
    def make(add_object):
        copies = [add_object(text_widget()) for _ in range(count)]
        others = [(20 + index, 0, 21 + index, 1) for index in range(count)]
        annots = []
        for copy in copies:
            annots += [
                text_widget("x", rect=(1, 1, 2, 2)),
                text_widget(Parent=text_widget("x", Kids=ArrayObject([copy]))),
            ]
        annots += [text_widget("x", rect=rect) for rect in others]
        annots += [text_widget("x", value, rect=(1, 1, 2, 2)) for value in "ab"]
        return annots, [
            add_object(text_widget("x", Kids=ArrayObject(copies))),
            *(add_object(text_widget("x", rect=rect)) for rect in others),
            *(add_object(text_widget("x", value, rect=(1, 1, 2, 2))) for value in "ab"),
        ]

    return write_inline_form(make)


def with_long_value(shape, length):
    # a page lists a widget named "f" inline, with a long value:
    # - "rect": a /Rect of "length" strings "0", while /Fields lists a widget
    #   named "f" with a /Rect of four numbers
    # - "array": an /X of "length" empty arrays, while /Fields lists two
    #   widgets named "f" with an empty /X
    # - "string": a /V of "length" characters, while /Fields lists a copy of it
    #   and a widget named "f" with another /V
    if shape == "rect":
        widget = text_widget("f", rect=[TextStringObject("0")] * length)
        copies = [text_widget("f")]
    elif shape == "array":
        widget = text_widget("f", X=ArrayObject([ArrayObject()] * length))
        copies = [text_widget("f", X=ArrayObject()), text_widget("f", X=ArrayObject())]
    else:
        widget = text_widget("f", "a" * length)
        copies = [text_widget("f", "a" * length), text_widget("f", "other")]
    return with_inline_copies(widget, copies)


def with_large_unmatched_widget(shape, length):
    # a page lists inline a widget that has no copy it can reuse, with a value
    # of "length" nulls, and then a widget named "b", while /Fields lists two
    # widgets named "a" with other values and a copy of "b":
    # - "content": the first widget is named "a", with an /X of nulls, so it
    #   has the /T and /Rect of both widgets named "a" but neither is equal
    # - "title": the first widget's /T is the nulls, which isn't indexed
    # - "parent_title": the first widget's inline parent has the nulls as its
    #   /T, which isn't indexed, and an empty /Kids
    nulls = ArrayObject([NullObject()] * length)
    if shape == "content":
        first = text_widget("a", X=nulls)
    elif shape == "title":
        first = text_widget(nulls)
    else:
        first = text_widget(Parent=field_node(nulls, ArrayObject()))
    return write_inline_form(
        lambda add_object: (
            [first, text_widget("b", "new")],
            [
                add_object(text_widget("a", "x")),
                add_object(text_widget("a", "y")),
                add_object(text_widget("b", "old")),
            ],
        )
    )


def with_repeated_copy(shape, length):
    # /Fields lists the copy of an inline object twice, so it can't be the one
    # copy equal to it, and then the copy of a widget named "b":
    # - "widget": the page lists a widget named "a" with a /V of "length"
    #   characters, and then "b"
    # - "parent": the page lists a widget whose inline parent, named "p" with a
    #   /V of "length" characters, lists the widget's copy in /Kids, and then
    #   "b"
    text = "a" * length

    def make(add_object):
        if shape == "widget":
            first = text_widget("a", text)
            copy = add_object(text_widget("a", text))
        else:
            kids = ArrayObject([add_object(text_widget())])
            first = text_widget(Parent=field_node("p", kids, V=TextStringObject(text)))
            copy = add_object(field_node("p", kids, V=TextStringObject(text)))
        return [first, text_widget("b", "new")], [
            copy,
            copy,
            add_object(text_widget("b", "old")),
        ]

    return write_inline_form(make)


def damaged_lazy_object(location):
    """Corrupt an indirect dictionary without shifting any cross-reference offsets."""
    with Pdf.open(BytesIO(text_fields(["a"]))) as pdf, BytesIO() as out:
        entry = pdf.make_indirect(
            Dictionary(S=Name.JavaScript, JS="test", Title="test")
        )
        if location == "info":
            pdf.trailer.Info = entry
        elif location == "open":
            pdf.Root.OpenAction = entry
        elif location == "font":
            pdf.Root.AcroForm.DR = Dictionary(Font=Dictionary(Broken=entry))
        elif location == "font-resources":
            pdf.Root.AcroForm.DR = Dictionary(Font=entry)
        else:
            pdf.pages[0].obj.Test = entry
        pdf.save(out, object_stream_mode=ObjectStreamMode.disable)
        return out.getvalue().replace(b"<< /JS ", b"[[ /JS ")


def shifted_startxref(stream):
    """Make pypdf repair the final cross-reference offset and log warnings."""
    offset = list(re.finditer(rb"startxref\s+(\d+)", stream))[-1]
    return (
        stream[: offset.start(1)]
        + str(int(offset[1]) + 3).encode()
        + stream[offset.end(1) :]
    )
