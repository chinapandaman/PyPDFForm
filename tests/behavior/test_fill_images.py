import os
from functools import partial
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import pytest
from pikepdf import Pdf
from PIL import UnidentifiedImageError
from pypdf import PdfReader, PdfWriter

from PyPDFForm import (
    BlankPage,
    DigitalSignature,
    Fields,
    InvalidInputError,
    PdfArray,
    PdfWrapper,
)
from PyPDFForm._lib.operations.sign import sign_fields
from PyPDFForm._lib.wrapper import fill as wrapper_fill
from tests.support.builders import (
    SIGNING_TIME,
    make_signer_id,
    palette_key_png,
    with_repeated_widget,
)
from tests.support.checks import (
    assert_drawn_image,
    assert_error_category,
    assert_image_button,
    find_widget,
    get_normal_appearance,
    get_page_images,
    page_contents,
)

# where the image field of sample_template_with_image_field shows a stretched
# image, from the lower left corner of its widget: two points inside its
# edges, as Acrobat shows it in the PDF of #2345
ICON_AREA = (2, 2, 226.626, 149.158)
# where it shows sample_png_image.png with preserve_aspect_ratio, fitted in
# the icon area and centered, and where it draws it on the page, fitted in
# the whole field
FITTED_AREA = (2, 12.84, 226.626, 127.477)
DRAWN_FITTED_AREA = (0, 11.715, 230.626, 129.727)
# where a 300 x 150 image field that Fields.ImageField creates, with its
# border, shows sample_png_image.png with preserve_aspect_ratio
CREATED_FITTED_AREA = (20.222, 2, 259.556, 146)
MODES = {
    "default": {},
    "need-appearances": {"need_appearances": True},
    "generate-appearance-streams": {"generate_appearance_streams": True},
}


@pytest.mark.parametrize(
    ("template", "key", "preserve_aspect_ratio"),
    [
        ("sample_template_with_image_field.pdf", "image_1", False),
        (
            os.path.join("signature", "sample_template_with_signature.pdf"),
            "signature",
            True,
        ),
    ],
    ids=["image", "signature"],
)
def test_draw_on_page_default(pdf_samples, template, key, preserve_aspect_ratio):
    widget = PdfWrapper(os.path.join(pdf_samples, template)).widgets[key]

    assert widget.draw_on_page is False
    assert widget.preserve_aspect_ratio is preserve_aspect_ratio


@pytest.mark.parametrize(
    ("value", "builtin", "message"),
    [
        ("yes", TypeError, "must be True or False, not str."),
        (1, TypeError, "must be True or False, not int."),
        (None, TypeError, "cannot be None."),
    ],
)
@pytest.mark.parametrize(
    ("template", "key", "label"),
    [
        ("sample_template_with_image_field.pdf", "image_1", "Image field 'image_1'"),
        (
            os.path.join("signature", "sample_template_with_signature.pdf"),
            "signature",
            "Signature field 'signature'",
        ),
    ],
    ids=["image", "signature"],
)
def test_reject_draw_on_page(
    pdf_samples, template, key, label, value, builtin, message
):
    widget = PdfWrapper(os.path.join(pdf_samples, template)).widgets[key]

    with pytest.raises(InvalidInputError) as error:
        widget.draw_on_page = value

    assert_error_category(error.value, InvalidInputError, builtin)
    assert str(error.value) == f"{label} property 'draw_on_page' {message}"
    assert widget.draw_on_page is False


@pytest.mark.parametrize(
    ("template", "key", "label"),
    [
        ("sample_template.pdf", "test", "Text field 'test'"),
        ("sample_template.pdf", "check", "Checkbox field 'check'"),
        ("sample_template_with_radio_button.pdf", "radio_1", "Radio field 'radio_1'"),
        (
            os.path.join("dropdown", "sample_template_with_dropdown.pdf"),
            "dropdown_1",
            "Dropdown field 'dropdown_1'",
        ),
    ],
)
def test_other_widgets_reject_draw_on_page(pdf_samples, template, key, label):
    widget = PdfWrapper(os.path.join(pdf_samples, template)).widgets[key]

    with pytest.raises(InvalidInputError) as error:
        widget.draw_on_page = True

    assert_error_category(error.value, InvalidInputError, AttributeError)
    assert str(error.value) == f"{label} does not support property 'draw_on_page'."
    assert "draw_on_page" not in vars(widget)


def test_draw_on_page_alone_changes_nothing(sample_template_with_image_field):
    # the setting is only on the widget, so the PDF doesn't change until an
    # image is filled, and filling other fields neither draws nor removes it
    obj = PdfWrapper(sample_template_with_image_field)
    output = obj.read()
    contents = page_contents(obj)

    obj.widgets["image_1"].draw_on_page = True

    assert not obj.widgets["image_1"].hooks_to_trigger
    assert obj.read() == output
    obj.fill({"test": "filled"})
    assert "image_1" in obj.widgets
    assert "image_1" in PdfWrapper(obj.read()).widgets
    assert page_contents(obj) == contents


@pytest.mark.parametrize("supply", ["path", "path-object", "bytes", "reader"])
@pytest.mark.parametrize("mode", list(MODES))
def test_fill_keeps_image_field(
    sample_template_with_image_field,
    image_samples,
    mode,
    supply,
    assert_valid_appearances,
    assert_page_ownership,
):
    # the field stays, shows the image, which is then the field's, and keeps
    # its widget, its settings and the appearance setting of the form; a
    # reader that is closed afterwards isn't read again
    template = sample_template_with_image_field
    path = os.path.join(image_samples, "sample_png_image.png")
    with open(path, "rb") as f:
        values = {"path": path, "path-object": Path(path), "bytes": f.read()}
    obj = PdfWrapper(template, **MODES[mode])
    widget = obj.widgets["image_1"]
    schema, sample_data = obj.schema, obj.sample_data

    with open(path, "rb") as reader:
        assert obj.fill({"image_1": values.get(supply, reader)}) is obj
    stream = obj.fill({"test": "later"}).read()

    assert obj.widgets["image_1"] is widget
    assert widget.value is None
    assert widget.stream is None
    assert obj.data["image_1"] is None
    assert obj.schema == schema
    assert obj.sample_data == sample_data
    assert widget.draw_on_page is False
    assert widget.preserve_aspect_ratio is False
    assert_image_button(stream, template, "image_1", path, ICON_AREA)
    assert_valid_appearances(stream)
    assert_page_ownership(stream)
    acroform = PdfReader(BytesIO(stream)).root_object["/AcroForm"]
    assert bool(acroform.get("/NeedAppearances")) is (mode == "need-appearances")
    reopened = PdfWrapper(stream)
    assert reopened.data["image_1"] is None
    assert reopened.data["test"] == "later"


@pytest.mark.parametrize("draw_on_page", [False, True], ids=["button", "page"])
@pytest.mark.parametrize("alpha", [bytes([0, 128]), None], ids=["partial", "opaque"])
def test_fill_palette_png(sample_template_with_image_field, draw_on_page, alpha):
    # Each palette entry can have its own opacity. The PDF must preserve
    # those samples and omit the soft mask for a palette without alpha.
    template = sample_template_with_image_field
    image = palette_key_png(transparency=alpha)
    obj = PdfWrapper(template)
    obj.widgets["image_1"].draw_on_page = draw_on_page

    stream = obj.fill({"image_1": image}).read()

    if draw_on_page:
        assert_drawn_image(stream, template, "image_1", image, alpha=alpha)
    else:
        assert_image_button(stream, template, "image_1", image, ICON_AREA, alpha=alpha)


@pytest.mark.parametrize("reopen", [False, True])
def test_fill_replaces_image(sample_template_with_image_field, image_samples, reopen):
    # filling the field again shows the new image instead, and the page
    # content stays the template's
    template = sample_template_with_image_field
    second = os.path.join(image_samples, "small_icon.png")
    obj = PdfWrapper(template).fill(
        {"image_1": os.path.join(image_samples, "sample_png_image.png")}
    )
    if reopen:
        obj = PdfWrapper(obj.read())

    obj.fill({"image_1": second})

    assert_image_button(obj.read(), template, "image_1", second, ICON_AREA)


@pytest.mark.parametrize("draw_on_page", [False, True], ids=["button", "page"])
def test_fill_preserves_aspect_ratio(
    sample_template_with_image_field, image_samples, draw_on_page
):
    # a button fits the image in its icon area, and a drawing in the field
    template = sample_template_with_image_field
    path = os.path.join(image_samples, "sample_png_image.png")
    obj = PdfWrapper(template)
    obj.widgets["image_1"].preserve_aspect_ratio = True
    obj.widgets["image_1"].draw_on_page = draw_on_page

    stream = obj.fill({"image_1": path}).read()

    if draw_on_page:
        assert_drawn_image(stream, template, "image_1", path, DRAWN_FITTED_AREA)
    else:
        assert_image_button(stream, template, "image_1", path, FITTED_AREA)


def test_signature_keeps_aspect_ratio_setting(
    sample_template_with_signature, image_samples, monkeypatch
):
    # preserve_aspect_ratio stays as it is when draw_on_page changes either
    # way, and only drawing uses it: a signature made at the same time looks
    # the same with either value, and without it a drawing fills the field
    template = sample_template_with_signature
    image = os.path.join(image_samples, "sample_signature.png")
    monkeypatch.setattr(
        wrapper_fill, "sign_fields", partial(sign_fields, when=SIGNING_TIME)
    )
    appearances = []
    for preserve_aspect_ratio in (True, False):
        obj = PdfWrapper(template)
        widget = obj.widgets["signature"]
        widget.preserve_aspect_ratio = preserve_aspect_ratio
        widget.draw_on_page = True
        widget.draw_on_page = False

        obj.fill({"signature": DigitalSignature(make_signer_id())})

        assert widget.preserve_aspect_ratio is preserve_aspect_ratio
        appearances.append(get_normal_appearance(obj.read(), "signature"))
    assert appearances[0] is not None
    assert appearances[0] == appearances[1]

    obj = PdfWrapper(template)
    widget = obj.widgets["signature"]
    widget.preserve_aspect_ratio = False
    widget.draw_on_page = True
    widget.draw_on_page = False
    widget.draw_on_page = True
    assert widget.preserve_aspect_ratio is False
    stream = obj.fill({"signature": image}).read()
    assert_drawn_image(stream, template, "signature", image)


@pytest.mark.parametrize("mode", list(MODES))
@pytest.mark.parametrize("draw_on_page", [False, True], ids=["button", "page"])
def test_fill_each_widget_of_key(
    sample_template_with_image_field, image_samples, draw_on_page, mode
):
    # each widget of the field shows the image, from one icon, or with
    # draw_on_page each is drawn once and removed; a reader is read once
    template = with_repeated_widget(sample_template_with_image_field, "image_1", 250)
    path = os.path.join(image_samples, "sample_png_image.png")
    obj = PdfWrapper(template, **MODES[mode])
    obj.widgets["image_1"].draw_on_page = draw_on_page

    with open(path, "rb") as reader:
        stream = obj.fill({"image_1": reader}).read()

    if draw_on_page:
        assert_drawn_image(stream, template, "image_1", path)
        assert "image_1" not in PdfWrapper(stream).widgets
    else:
        assert_image_button(stream, template, "image_1", path, ICON_AREA)
        with Pdf.open(BytesIO(stream)) as pdf:
            (field,) = [
                each for each in pdf.Root.AcroForm.Fields if each.get("/T") == "image_1"
            ]
            assert len({kid.MK.I.objgen for kid in field.Kids}) == 1


def test_fill_both_choices_with_signature(image_samples):
    # an image field that keeps its widget, one drawn on the page and a
    # signature, filled together; drawing rebuilds the widgets, which keeps
    # the kept field's widget, its settings and its consumed value, so a later
    # fill doesn't show or draw anything again
    created = (
        PdfWrapper(BlankPage())
        .bulk_create_fields(
            [
                Fields.ImageField("photo", 1, 100, 400, width=300, height=150),
                Fields.ImageField("logo", 1, 100, 200, width=150, height=150),
                Fields.SignatureField("sign", 1, 300, 200, width=200, height=80),
                Fields.TextField("note", 1, 100, 650, width=200, height=30),
            ]
        )
        .read()
    )
    photo, logo, signature = (
        os.path.join(image_samples, each)
        for each in ("sample_png_image.png", "small_icon.png", "sample_signature.png")
    )
    obj = PdfWrapper(created)
    widget = obj.widgets["photo"]
    widget.preserve_aspect_ratio = True
    obj.widgets["logo"].draw_on_page = True
    obj.widgets["sign"].draw_on_page = True
    drawn = PdfWrapper(created)
    drawn.widgets["logo"].draw_on_page = True
    drawn.widgets["sign"].draw_on_page = True
    drawn = drawn.fill({"logo": logo, "sign": signature, "note": "x"}).read()

    obj.fill({"photo": photo, "logo": logo, "sign": signature, "note": "x"})
    stream = obj.read()

    assert set(obj.widgets) == {"photo", "note"}
    assert obj.widgets["photo"] is widget
    assert widget.preserve_aspect_ratio is True
    assert widget.draw_on_page is False
    assert obj.data == {"photo": None, "note": "x"}
    # the photo is shown, and the page draws the logo and the signature
    assert_image_button(stream, drawn, "photo", photo, CREATED_FITTED_AREA)
    assert len(PdfReader(BytesIO(stream)).pages[0].images) == 2

    obj.fill({"note": "y"})
    later = obj.read()
    assert_image_button(later, drawn, "photo", photo, CREATED_FITTED_AREA)
    assert page_contents(PdfWrapper(later)) == page_contents(PdfWrapper(stream))


def test_fill_assigned_image(sample_template_with_image_field, image_samples):
    # an image assigned to the field's value is shown by the next fill, which
    # consumes it
    template = sample_template_with_image_field
    path = os.path.join(image_samples, "small_icon.png")
    obj = PdfWrapper(template)
    obj.widgets["image_1"].value = path

    stream = obj.fill({}).read()

    assert_image_button(stream, template, "image_1", path, ICON_AREA)
    assert obj.widgets["image_1"].value is None


@pytest.mark.parametrize("draw_on_page", [False, True], ids=["button", "page"])
@pytest.mark.parametrize("how", ["omitted", "none", "canceled"])
def test_fill_without_image_leaves_field(
    sample_template_with_image_field, image_samples, how, draw_on_page
):
    # without an image to fill, the field keeps what it shows, whichever the
    # choice, and canceling an assigned image keeps it too
    template = sample_template_with_image_field
    shown = os.path.join(image_samples, "sample_png_image.png")
    obj = PdfWrapper(template).fill({"image_1": shown})
    obj.widgets["image_1"].draw_on_page = draw_on_page
    data = {"test": "filled"}
    if how == "none":
        data["image_1"] = None
    elif how == "canceled":
        obj.widgets["image_1"].value = os.path.join(image_samples, "small_icon.png")
        obj.widgets["image_1"].value = None

    stream = obj.fill(data).read()

    assert "image_1" in obj.widgets
    assert_image_button(stream, template, "image_1", shown, ICON_AREA)


@pytest.mark.parametrize("supply", ["path", "reader"])
def test_fill_readonly_keeps_image_field(
    sample_template_with_image_field, image_samples, supply
):
    # readonly makes the button read-only but keeps it and its import action
    template = sample_template_with_image_field
    path = os.path.join(image_samples, "small_icon.png")
    obj = PdfWrapper(template)

    with open(path, "rb") as reader:
        stream = obj.fill(
            {"image_1": path if supply == "path" else reader}, readonly=True
        ).read()

    assert obj.widgets["image_1"].readonly is True
    reopened = PdfWrapper(stream)
    assert reopened.widgets["image_1"].readonly is True
    widget = find_widget(stream, "image_1")
    assert widget["/Ff"] == 65536 | 1
    assert widget["/A"]["/JS"] == find_widget(template, "image_1")["/A"]["/JS"]
    assert "/I" in widget["/MK"]


@pytest.mark.parametrize(
    ("image", "error"),
    [(b"not an image", UnidentifiedImageError), ("missing.png", FileNotFoundError)],
    ids=["not-an-image", "missing"],
)
def test_failed_image_fill_can_be_retried(
    sample_template_with_image_field, image_samples, image, error
):
    # a fill that fails to read the image keeps the PDF, the widgets, the
    # pending image and the queued changes, so a retry with a valid image
    # shows it
    template = sample_template_with_image_field
    obj = PdfWrapper(template).fill(
        {"image_1": os.path.join(image_samples, "sample_png_image.png")}
    )
    widgets = dict(obj.widgets)
    obj.widgets["test"].tooltip = "queued"
    hooks = list(obj.widgets["test"].hooks_to_trigger)
    stored = vars(obj)["_stream"]
    if isinstance(image, str):
        image = os.path.join(image_samples, image)

    with pytest.raises(error):
        obj.fill({"image_1": image})

    assert vars(obj)["_stream"] == stored
    assert all(obj.widgets[key] is widget for key, widget in widgets.items())
    assert set(obj.widgets) == set(widgets)
    assert obj.widgets["image_1"].value is None
    assert obj.widgets["test"].hooks_to_trigger == hooks
    retry = os.path.join(image_samples, "small_icon.png")
    stream = obj.fill({"image_1": retry}).read()
    assert_image_button(stream, template, "image_1", retry, ICON_AREA)
    assert PdfWrapper(stream).widgets["test"].tooltip == "queued"


def test_failed_write_keeps_pending_image(
    sample_template_with_image_field, image_samples
):
    # a fill whose PDF can't be written keeps an assigned image pending, so a
    # retry shows it
    template = sample_template_with_image_field
    path = os.path.join(image_samples, "small_icon.png")
    obj = PdfWrapper(template)
    widget = obj.widgets["image_1"]
    widget.value = path
    before = vars(obj)["_stream"]

    with (
        patch.object(PdfWriter, "write", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        obj.fill({})

    assert vars(obj)["_stream"] == before
    assert obj.widgets["image_1"] is widget
    assert widget.value == path
    stream = obj.fill({}).read()
    assert_image_button(stream, template, "image_1", path, ICON_AREA)
    assert widget.value is None


class _Pipe:
    # a reader that can't be moved back, as a pipe

    def __init__(self, data):
        super().__init__()
        self._data = data

    def read(self):
        data, self._data = self._data, b""
        return data


class _CountingReader(BytesIO):
    # a reader that counts its reads

    reads = 0

    def read(self, *args):
        self.reads += 1
        return super().read(*args)


# each kind of field that fills from a reader: an image field that keeps its
# widget, one drawn on the page, and a signature field that draws its image
READER_FIELDS = {
    "button": (Fields.ImageField, False),
    "page": (Fields.ImageField, True),
    "signature": (Fields.SignatureField, True),
}


def _reader_form(kind, names=("a", "b")):
    # a form with a field of a kind for each name, in that order, 150 points
    # apart; a signature fills the whole field, as an image does
    field, draw = READER_FIELDS[kind]
    created = (
        PdfWrapper(BlankPage())
        .bulk_create_fields(
            [
                field(name, 1, 100, 400 - 150 * index, width=200, height=100)
                for index, name in enumerate(names)
            ]
        )
        .read()
    )
    obj = PdfWrapper(created)
    for each in obj.widgets.values():
        each.preserve_aspect_ratio = False
        each.draw_on_page = draw
    return created, obj


def _assert_reader_filled(kind, stream, template, image):
    # "a" shows or draws the image, and the rest is as in the template
    if kind == "button":
        assert_image_button(stream, template, "a", image, (2, 2, 196, 96))
    else:
        assert_drawn_image(stream, template, "a", image)


@pytest.mark.parametrize("failure", ["decode", "write"])
@pytest.mark.parametrize("seekable", [True, False], ids=["seekable", "pipe"])
@pytest.mark.parametrize("kind", list(READER_FIELDS))
def test_failed_fill_rewinds_pending_reader(image_samples, kind, seekable, failure):
    # a fill that fails after reading the reader assigned to "a" moves it
    # back to where it was, or gives "a" the bytes a pipe gave, so a retry
    # that doesn't assign "a" again fills it
    image = Path(image_samples, "sample_png_image.png").read_bytes()
    other = Path(image_samples, "small_icon.png").read_bytes()
    _, obj = _reader_form(kind)
    if seekable:
        reader = _CountingReader(b"prefix" + image)
        reader.seek(6)
    else:
        reader = _Pipe(image)
    obj.widgets["a"].value = reader

    if failure == "decode":
        with pytest.raises(InvalidInputError, match="field 'b'"):
            obj.fill({"b": b"broken"})
    else:
        with (
            patch.object(PdfWriter, "write", side_effect=RuntimeError),
            pytest.raises(RuntimeError),
        ):
            obj.fill({"b": other})

    value = obj.widgets["a"].value
    if seekable:
        assert value is reader
        assert reader.reads == 1
        assert reader.tell() == 6
    else:
        assert isinstance(value, BytesIO)
        assert value.getvalue() == image
        assert value.tell() == 0
    stream = obj.fill({"b": other}).read()
    # the retry fills both, as a fill of both from bytes does
    expected = _reader_form(kind)[1].fill({"a": image, "b": other}).read()
    assert set(PdfWrapper(stream).widgets) == set(PdfWrapper(expected).widgets)
    assert get_page_images(stream) == get_page_images(expected)
    if kind == "button":
        # and "a" shows the image, with the rest as after filling only "b"
        reference = _reader_form(kind)[1].fill({"b": other}).read()
        _assert_reader_filled(kind, stream, reference, image)


@pytest.mark.parametrize("seekable", [True, False], ids=["seekable", "pipe"])
@pytest.mark.parametrize("kind", list(READER_FIELDS))
def test_failed_fill_restores_reader_read_for_other_key(image_samples, kind, seekable):
    # the reader assigned to "a" is supplied for "b" too, and "a" gets other
    # bytes, in a fill that fails on "c" after reading it for "b"; "a" gets
    # back what the reader gave, not the image the fill read for "a", so a
    # retry that doesn't assign "a" again fills it with the reader's image
    icon = Path(image_samples, "small_icon.png").read_bytes()
    other = Path(image_samples, "sample_png_image.png").read_bytes()
    created, obj = _reader_form(kind, ("a", "b", "c"))
    reader = _CountingReader(icon) if seekable else _Pipe(icon)
    obj.widgets["a"].value = reader

    with pytest.raises(InvalidInputError, match="field 'c'"):
        obj.fill({"a": other, "b": reader, "c": b"broken"})

    value = obj.widgets["a"].value
    if seekable:
        assert value is reader
        assert reader.reads == 1
        assert reader.tell() == 0
    else:
        assert isinstance(value, BytesIO)
        assert value.getvalue() == icon
    assert obj.widgets["b"].value is None
    stream = obj.fill({}).read()
    _assert_reader_filled(kind, stream, created, icon)


@pytest.mark.parametrize("kind", list(READER_FIELDS))
def test_failed_fill_rewinds_supplied_reader(image_samples, kind):
    # a reader supplied to a fill that fails after reading it is moved back,
    # and its field is left unfilled, so a retry with the same reader fills it
    image = Path(image_samples, "sample_png_image.png").read_bytes()
    created, obj = _reader_form(kind)
    reader = _CountingReader(image)

    with pytest.raises(InvalidInputError, match="field 'b'"):
        obj.fill({"a": reader, "b": b"broken"})

    assert obj.widgets["a"].value is None
    assert reader.reads == 1
    assert reader.tell() == 0
    stream = obj.fill({"a": reader}).read()
    _assert_reader_filled(kind, stream, created, image)


@pytest.mark.parametrize(
    ("template", "key", "defaults"),
    [
        ("sample_template_with_image_field.pdf", "image_1", (False, False)),
        (
            os.path.join("signature", "sample_template_with_signature.pdf"),
            "signature",
            (False, True),
        ),
    ],
    ids=["image", "signature"],
)
def test_copies_keep_or_reset_image_settings(pdf_samples, template, key, defaults):
    # a one-input merge copies the widgets, with their settings; reopening
    # the PDF, extracting a page and merging two PDFs read the PDF, which
    # doesn't hold them, so the settings are the defaults again
    path = os.path.join(pdf_samples, template)
    obj = PdfWrapper(path)
    widget = obj.widgets[key]
    changed = tuple(not each for each in defaults)
    widget.draw_on_page, widget.preserve_aspect_ratio = changed

    def settings(form, name=key):
        each = form.widgets[name]
        return each.draw_on_page, each.preserve_aspect_ratio

    merged, _ = PdfArray([obj]).merge()
    assert settings(merged) == changed
    assert settings(PdfWrapper(obj.read())) == defaults
    assert settings(obj.pages[0]) == defaults
    merged, _ = PdfArray([obj, PdfWrapper(path)]).merge()
    assert settings(merged) == defaults
    assert settings(merged, f"{key}-1") == defaults
    assert settings(obj) == changed
