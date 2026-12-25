# -*- coding: utf-8 -*-

import os
from io import BytesIO

import pytest
from pikepdf import Pdf

from PyPDFForm import BlankPage, Fields, PdfArray, PdfWrapper, RawElements
from tests.support.builders import (
    under_parents,
    with_encryption,
    with_repeated_widget,
    with_shared_button,
)
from tests.support.checks import (
    assert_drawn_image,
    assert_drawn_images,
    assert_drawn_raw_pages,
    assert_image_button,
    describe_encryption,
    describe_widget_entries,
    get_icon_images,
    get_link_targets,
)

# where the image field of sample_template_with_image_field shows a stretched
# image, from the lower left corner of its widget: two points inside its
# edges, as Acrobat shows it in the PDF of #2345; and where it draws
# sample_png_image.png on the page with preserve_aspect_ratio, fitted in the
# whole field
ICON_AREA = (2, 2, 226.626, 149.158)
DRAWN_FITTED_AREA = (0, 11.715, 230.626, 129.727)
# where the tests draw small_icon.png on a page before filling, (x, y, width,
# height) on the page
PAGE_IMAGE_BOX = (20, 600, 50, 50)

# copies of a form whose image_1 has draw_on_page and preserve_aspect_ratio,
# made from the form and its template: the copy, the keys of its copies of
# image_1, and whether they keep both settings. A one-input merge copies the
# widgets with their settings. The other copies read the PDF, which doesn't
# hold them.
SETTING_COPIES = {
    "merge": (lambda pdf, _: PdfArray([pdf]).merge().pdf, ["image_1"], True),
    "merge-template": (
        lambda pdf, template: PdfArray([pdf, PdfWrapper(template)]).merge().pdf,
        ["image_1", "image_1-1"],
        False,
    ),
    "extract": (lambda pdf, _: pdf.pages[0], ["image_1"], False),
    "reopen": (lambda pdf, _: PdfWrapper(pdf.read()), ["image_1"], False),
}

# copies of the first page of a form, the full names of their copies of
# image_1, and the page of the form that each page copies
PAGE_COPIES = {
    "extract": (lambda pdf: pdf.pages[0], ["image_1"], [1]),
    "merge-pages": (
        lambda pdf: PdfArray([pdf.pages[0], pdf.pages[0]]).merge().pdf,
        ["image_1", "image_1-1"],
        [1, 1],
    ),
    "merge-forms": (
        lambda pdf: PdfArray([pdf, pdf]).merge().pdf,
        ["image_1", "image_1-1"],
        [1, 2, 3, 1, 2, 3],
    ),
}

# fields that share a key with an image field, made from
# sample_template_with_image_field: the template, the wrapper's options, the
# key, the full names of the image fields that it fills and of the fields that
# it must leave alone
KEY_SHARING = {
    # one field with a second widget of another size
    "repeated": (
        lambda stream: with_repeated_widget(stream, "image_1", 250, (100, 50)),
        {},
        "image_1",
        ["image_1"],
        [],
    ),
    # two fields with the short name "photo" below different parents, whose
    # widgets share their appearance dictionary and characteristics, the
    # second above the first
    "short-names": (
        lambda stream: under_parents(
            with_shared_button(stream, "image_1", "image_2", 250),
            ["image_1", "image_2"],
            "photo",
        ),
        {},
        "photo",
        ["image_1.photo", "image_2.photo"],
        [],
    ),
    "full-names": (
        lambda stream: under_parents(
            with_shared_button(stream, "image_1", "image_2", 250),
            ["image_1", "image_2"],
            "photo",
        ),
        {"use_full_widget_name": True},
        "image_1.photo",
        ["image_1.photo"],
        ["image_2.photo"],
    ),
    # a text field and a signature named "photo" below parents, before the
    # image field "photo", which gives the key its type; one call would create
    # the image field before the text field
    "other-types": (
        lambda _: under_parents(
            PdfWrapper(BlankPage())
            .bulk_create_fields(
                [
                    Fields.TextField("note", 1, 100, 650, width=200, height=30),
                    Fields.SignatureField("sign", 1, 100, 550, width=200, height=80),
                ]
            )
            .bulk_create_fields(
                [Fields.ImageField("photo", 1, 100, 300, width=300, height=150)]
            )
            .read(),
            ["note", "sign"],
            "photo",
        ),
        {},
        "photo",
        ["photo"],
        ["note.photo", "sign.photo"],
    ),
}

# what a retained image button shares its form with: images on pages 1 and
# 2, encryption, or text appearances that PyPDFForm generates; the template,
# made from sample_template_with_image_field and an image, the wrapper's
# options, and the pages that draw the image in PAGE_IMAGE_BOX
SURROUNDINGS = {
    "page-images": (
        lambda stream, image: (
            PdfWrapper(stream)
            .draw(
                [
                    RawElements.RawImage(image, 1, *PAGE_IMAGE_BOX),
                    RawElements.RawImage(image, 2, *PAGE_IMAGE_BOX),
                ]
            )
            .read()
        ),
        {},
        [1, 2],
    ),
    "encrypted": (lambda stream, _: with_encryption(stream), {}, []),
    "generated": (
        lambda stream, _: stream,
        {"generate_appearance_streams": True},
        [],
    ),
}

# operations on a filled form, the full names of the copies of image_1, and
# the page of the form that each page copies
COPIES = {
    "reopen": (lambda pdf: PdfWrapper(pdf.read()), ["image_1"], [1, 2, 3]),
    "extract": (lambda pdf: pdf.pages[0], ["image_1"], [1]),
    "merge": (
        lambda pdf: PdfArray([pdf, pdf]).merge().pdf,
        ["image_1", "image_1-1"],
        [1, 2, 3, 1, 2, 3],
    ),
}


class _Pipe:
    # a reader that gives its bytes once, as a pipe, and counts its reads

    reads = 0

    def __init__(self, data):
        super().__init__()
        self._data = data

    def read(self):
        self.reads += 1
        data, self._data = self._data, b""
        return data


def _suffixes(names):
    # what merging added to image_1 in each of these names, such as "-1"
    return [name.removeprefix("image_1") for name in names]


@pytest.mark.parametrize("copy", list(SETTING_COPIES))
def test_copy_fills_with_its_image_settings(
    sample_template_with_image_field, image_samples, copy, assert_page_ownership
):
    # each copy of a form whose image_1 has both settings fills as its own
    # settings say, without assigning them again: a one-input merge keeps
    # both, so it draws the image proportionally on the page and removes the
    # button, and the other copies keep each button and stretch the image in
    # it; the original keeps its settings and its unfilled button
    template = sample_template_with_image_field
    image = os.path.join(image_samples, "sample_png_image.png")
    make, keys, kept = SETTING_COPIES[copy]
    obj = PdfWrapper(template)
    obj.widgets["image_1"].draw_on_page = True
    obj.widgets["image_1"].preserve_aspect_ratio = True
    blank = make(PdfWrapper(template), template).read()

    result = make(obj, template)

    assert [
        (result.widgets[key].draw_on_page, result.widgets[key].preserve_aspect_ratio)
        for key in keys
    ] == [(kept, kept)] * len(keys)
    stream = result.fill(dict.fromkeys(keys, image)).read()
    reopened = PdfWrapper(stream)
    if kept:
        assert_drawn_image(stream, blank, "image_1", image, DRAWN_FITTED_AREA)
        assert "image_1" not in reopened.widgets
    else:
        for key in keys:
            assert_image_button(stream, blank, key, image, ICON_AREA)
        assert set(keys) <= set(reopened.widgets)
    assert_page_ownership(stream)
    assert obj.widgets["image_1"].draw_on_page is True
    assert obj.widgets["image_1"].preserve_aspect_ratio is True
    assert obj.read() == PdfWrapper(template).read()


@pytest.mark.parametrize("copy", list(PAGE_COPIES))
def test_copies_keep_drawn_image(
    sample_template_with_image_field,
    image_samples,
    copy,
    assert_page_ownership,
    assert_valid_appearances,
):
    # filling image_1 with draw_on_page draws the image on page 1 and removes
    # the field; each copy of the page draws it once, over the image that
    # the page already drew, has no image button and keeps the values of the
    # other fields
    image = os.path.join(image_samples, "sample_png_image.png")
    icon = os.path.join(image_samples, "small_icon.png")
    template = (
        PdfWrapper(sample_template_with_image_field)
        .draw([RawElements.RawImage(icon, 1, *PAGE_IMAGE_BOX)])
        .read()
    )
    make, names, sources = PAGE_COPIES[copy]
    obj = PdfWrapper(template)
    obj.widgets["image_1"].draw_on_page = True
    obj.fill({"image_1": image, "test": "kept", "check": True})

    stream = make(obj).read()

    blank = make(PdfWrapper(template)).read()
    assert_drawn_images(stream, blank, names, image)
    # each copy of page 1 draws the icon, as the same copy of the template
    # without it shows
    assert_drawn_raw_pages(
        blank,
        make(PdfWrapper(sample_template_with_image_field)).read(),
        {
            number: [(PAGE_IMAGE_BOX, icon, None)]
            for number, source in enumerate(sources, 1)
            if source == 1
        },
    )
    reopened = PdfWrapper(stream)
    assert not [key for key in reopened.widgets if str(key).startswith("image_1")]
    for suffix in _suffixes(names):
        assert reopened.data[f"test{suffix}"] == "kept"
        assert reopened.data[f"check{suffix}"] is True
    assert_page_ownership(stream)
    assert_valid_appearances(stream)


@pytest.mark.parametrize("rename", [False, True], ids=["key", "renamed"])
def test_drawing_one_copy_keeps_the_other_button(
    sample_template_with_image_field, image_samples, rename, assert_page_ownership
):
    # two retained copies of image_1 that show the gradient, merged from one
    # page; with draw_on_page on the second, a different image is drawn once
    # on its page, without the gradient below it, and the second button is
    # gone, while the first keeps its icon and import action. Renaming the
    # second copy first keeps the setting, which reopening the PDF resets.
    template = sample_template_with_image_field
    gradient = os.path.join(image_samples, "sample_png_image.png")
    image = os.path.join(image_samples, "sample_transparent_png.png")
    filled = PdfWrapper(template).fill({"image_1": gradient})
    obj = PdfArray([filled.pages[0], filled.pages[0]]).merge().pdf
    blank = PdfArray([PdfWrapper(template).pages[0]] * 2).merge().pdf
    key = "image_1-1"
    obj.widgets[key].draw_on_page = True
    if rename:
        for each in (obj, blank):
            each.update_widget_key(key, "logo").commit_widget_key_updates()
        key = "logo"
        assert obj.widgets[key].draw_on_page is True
    before = obj.read()
    assert PdfWrapper(before).widgets[key].draw_on_page is False
    blank.widgets[key].draw_on_page = True
    drawn = blank.fill({key: image}).read()

    stream = obj.fill({key: image}).read()

    assert_drawn_image(stream, before, key, image)
    assert_image_button(stream, drawn, "image_1", gradient, ICON_AREA)
    # the first button keeps every entry, its import action included
    assert describe_widget_entries(stream, "image_1") == describe_widget_entries(
        before, "image_1"
    )
    assert [each[:3] for each in get_icon_images(stream, "image_1")] == [
        each[:3] for each in get_icon_images(before, "image_1")
    ]
    assert key not in PdfWrapper(stream).widgets
    assert_page_ownership(stream)


@pytest.mark.parametrize("draw_on_page", [False, True], ids=["button", "page"])
@pytest.mark.parametrize("sharing", list(KEY_SHARING))
def test_fill_only_image_widgets_of_key(
    sample_template_with_image_field,
    image_samples,
    sharing,
    draw_on_page,
    assert_page_ownership,
):
    # filling the key reads the reader once, and shows the image in each
    # image widget of the key, from one icon, or draws it once for each and
    # removes them; the fields that it doesn't fill, even when they share
    # the key or appearance dictionaries, keep every entry
    build, options, key, filled, others = KEY_SHARING[sharing]
    template = build(sample_template_with_image_field)
    path = os.path.join(image_samples, "sample_png_image.png")
    with open(path, "rb") as f:
        reader = _Pipe(f.read())
    obj = PdfWrapper(template, **options)
    obj.widgets[key].draw_on_page = draw_on_page

    stream = obj.fill({key: reader}).read()

    assert reader.reads == 1
    if draw_on_page:
        assert_drawn_images(stream, template, filled, path)
    else:
        for name in filled:
            assert_image_button(
                stream,
                template,
                name,
                path,
                lambda width, height: (2, 2, width - 4, height - 4),
            )
        with Pdf.open(BytesIO(stream)) as pdf:
            icons = {
                annot.MK.I.objgen
                for page in pdf.pages
                for annot in page.get("/Annots", [])
                if "/I" in annot.get("/MK", {})
            }
        assert len(icons) == 1
    for name in others:
        assert describe_widget_entries(stream, name) == describe_widget_entries(
            template, name
        )
    assert_page_ownership(stream)


@pytest.mark.parametrize("copy", list(COPIES))
@pytest.mark.parametrize("surrounding", list(SURROUNDINGS))
def test_copies_keep_image_button_and_other_content(
    sample_template_with_image_field,
    image_samples,
    tmp_path,
    surrounding,
    copy,
    assert_page_ownership,
    assert_valid_appearances,
    assert_annotations_preserved,
):
    # a form with image_1 filled along with a text field and a checkbox,
    # written and opened again without changes, and then reopened, extracted
    # or merged, keeps each copy of the button with its icon, and everything
    # else as it is without the image: the annotations, links, images
    # already on the pages, generated text, values and encryption
    prepare, options, drawn_on = SURROUNDINGS[surrounding]
    make, names, sources = COPIES[copy]
    image = os.path.join(image_samples, "sample_png_image.png")
    icon = os.path.join(image_samples, "small_icon.png")
    template = prepare(sample_template_with_image_field, icon)
    values = {"test": "kept", "check": True}
    path = tmp_path / "filled.pdf"
    PdfWrapper(template, **options).fill({"image_1": image, **values}).write(path)
    without_image = PdfWrapper(template, **options).fill(values).read()

    stream = make(PdfWrapper(str(path), **options)).read()

    expected = make(PdfWrapper(without_image, **options)).read()
    for name in names:
        assert_image_button(stream, expected, name, image, ICON_AREA)
    if drawn_on:
        # each copy of pages 1 and 2 draws the icon, as the same copy of the
        # form without it shows
        clean = PdfWrapper(sample_template_with_image_field, **options).fill(values)
        assert_drawn_raw_pages(
            expected,
            make(clean).read(),
            {
                number: [(PAGE_IMAGE_BOX, icon, None)]
                for number, source in enumerate(sources, 1)
                if source in drawn_on
            },
        )
    assert_annotations_preserved(expected, stream, names)
    assert get_link_targets(stream) == get_link_targets(expected)
    assert describe_encryption(stream) == describe_encryption(expected)
    if surrounding == "encrypted":
        assert describe_encryption(stream) is not None
    reopened = PdfWrapper(stream)
    for suffix in _suffixes(names):
        assert reopened.data[f"test{suffix}"] == "kept"
        assert reopened.data[f"check{suffix}"] is True
        assert reopened.data[f"image_1{suffix}"] is None
    assert_page_ownership(stream)
    assert_valid_appearances(stream)
