"""Render the viewer matrix, image fields and signatures, and compare corpus pages.

The corpus comparison renders each sample before and after read(). The
signatures are checked and rendered by scripts/viewer_signatures.py. Run
`make viewers` from the repository root. See docs/dev_test.md for the
requirements and how to review the output.
"""

import math
import shutil
import subprocess
import tempfile
from importlib import import_module
from io import BytesIO
from pathlib import Path
from typing import NamedTuple

import pikepdf
from PIL import Image, ImageChops, ImageDraw, ImageStat

from PyPDFForm import Fields, PdfArray, PdfWrapper
from tests.support.builders import change_widgets, with_repeated_widget
from tests.support.checks import (
    assert_drawn_image,
    assert_image_button,
    assert_round_trip,
    assert_valid_appearances,
    assert_widgets_match_output,
    get_full_name,
)
from tests.support.corpus import ROOT, SAMPLES, load_manifest, sample_path

MODES = {
    "default": {},
    "need": {"need_appearances": True},
    "generated": {"generate_appearance_streams": True},
}
TEMPLATE = Path(SAMPLES, "sample_template.pdf")
FILLED = Path(SAMPLES, "sample_template_filled.pdf")
FONT = Path(ROOT, "font_samples/LiberationSerif-BoldItalic.ttf")
TEMP = Path(ROOT, "temp")
PRINT_THRESHOLD = 64
IMAGE_TEMPLATE = Path(SAMPLES, "sample_template_with_image_field.pdf")
# Acrobat's save of IMAGE_TEMPLATE after importing GRADIENT into image_1 (#2345)
ACROBAT_IMAGE = Path(SAMPLES, "scenario/issues/PPF-2345.pdf")
GRADIENT = Path(ROOT, "image_samples/sample_png_image.png")
TRANSPARENT = Path(ROOT, "image_samples/sample_transparent_png.png")
PORTRAIT = Path(ROOT, "image_samples/vertical_image.jpg")
# Acrobat shows the icon of image_1 two points inside the edges of its widget
ICON_INSET = 2


def filled_cases(options):
    # Each crop is in points from the top left of the indicated page.
    for name, properties, value in [
        ("winansi", {}, "café naïve"),
        ("font", {"font": "registered"}, "Registered font"),
        ("multiline", {"multiline": True}, "First line\nSecond line"),
        ("center", {"alignment": 1}, "centered"),
        ("right", {"alignment": 2}, "right"),
        ("comb", {"max_length": 6, "comb": True}, "ABCDEF"),
    ]:
        form = PdfWrapper(TEMPLATE.read_bytes(), **options)
        if name == "font":
            form.register_font("registered", FONT.read_bytes())
        for key, setting in properties.items():
            setattr(form.widgets["test"], key, setting)
        yield name, form, {"test": value}, 1, (69, 102, 310, 136)

    position = {
        "name": "new",
        "page_number": 1,
        "x": 100,
        "y": 300,
        "width": 160,
        "height": 28,
    }
    for name, field, value in [
        (
            "dropdown",
            Fields.DropdownField(
                **position,
                options=[("Apple", "A"), ("Grape", "G")],
            ),
            1,
        ),
        (
            "created",
            Fields.TextField(
                **position,
                alignment=1,
                bg_color=(1, 1, 0),
                border_color=(0, 0, 1),
                border_width=2,
            ),
            "Hello",
        ),
    ]:
        form = PdfWrapper(TEMPLATE.read_bytes(), **options).bulk_create_fields([field])
        yield name, form, {"new": value}, 1, (95, 459, 265, 497)

    korean = Path(SAMPLES, "multi_language/ko/ko.pdf")
    yield (
        "korean",
        PdfWrapper(korean.read_bytes(), **options),
        {"상호": "한국", "성명": "홍길동"},
        1,
        (110, 195, 243, 252),
    )
    yield (
        "existing",
        PdfWrapper(FILLED.read_bytes(), **options),
        {"test": "new"},
        1,
        (69, 102, 383, 136),
    )


def malformed_cases():
    # PPF-2153. Both fields are on page 2. Keep the checkbox value /Yes.
    def without_normal(widget):
        widget.AP = pikepdf.Dictionary(D=widget.AP.N)

    for appearance, state in [
        ("states", "Missing"),
        ("states", None),
        ("absent", "Yes"),
        ("absent", "Missing"),
        ("absent", None),
        ("no-normal", "Yes"),
    ]:

        def checkbox(widget, appearance=appearance, state=state):
            if appearance == "absent":
                del widget.AP
            if appearance == "no-normal":
                without_normal(widget)
            if state is None:
                del widget.AS
            else:
                widget.AS = pikepdf.Name(f"/{state}")

        stream = change_widgets(
            FILLED.read_bytes(), {"test_2": without_normal, "check_2": checkbox}
        )
        yield f"{appearance}-{state or 'absent'}", stream


def poppler(stream, page, scale, annotations=True):
    command = [
        "pdftoppm",
        "-f",
        str(page),
        "-l",
        str(page),
        "-singlefile",
        "-r",
        str(72 * scale),
        *([] if annotations else ["-hide-annotations"]),
        "-",
    ]
    ppm = subprocess.check_output(command, input=stream)
    with Image.open(BytesIO(ppm)) as image:
        return image.convert("RGB")


def pdfium_page(stream, page, scale, printing=False, annotations=True):
    pdfium = import_module("pypdfium2")
    with pdfium.PdfDocument(stream) as doc:
        doc.init_forms()
        widget_page = doc[page - 1]
        if printing:
            # The bitmap print flag alone still draws widgets for the screen.
            # Flattening applies the print flags and invalidates the page handle.
            widget_page.flatten(pdfium.raw.FLAT_PRINT)
            widget_page.close()
            widget_page = doc[page - 1]
        drawn = annotations and not printing
        bitmap = widget_page.render(
            scale=scale,
            optimize_mode="print" if printing else None,
            may_draw_forms=drawn,
            draw_annots=drawn,
        )
        return bitmap.to_pil().convert("RGB")


def mupdf_page(stream, page, scale, annotations=True):
    mupdf = import_module("pymupdf")
    with mupdf.open(stream=stream, filetype="pdf") as doc:
        pixmap = doc[page - 1].get_pixmap(dpi=72 * scale, annots=annotations)
        return pixmap.pil_image().convert("RGB")


def differs(before, after, *, threshold=None):
    if before.size != after.size:
        return True
    difference = ImageChops.difference(before, after)
    if threshold is None:
        return difference.getbbox() is not None
    # Ignore small antialiasing differences in the print comparison only.
    return difference.convert("L").getextrema()[1] >= threshold


def render(path, stream, page, box):
    """Keep the PDF and the same crop from each of the five rendering paths."""
    path.with_suffix(".pdf").write_bytes(stream)
    crop = tuple(2 * coordinate for coordinate in box)
    width, height = crop[2] - crop[0], crop[3] - crop[1]
    sheet = Image.new("RGB", (width + 130, 5 * (height + 2)), "#eeeeee")
    draw = ImageDraw.Draw(sheet)

    def row(index, label, image):
        y = index * (height + 2)
        sheet.paste(image.crop(crop), (130, y))
        draw.text((8, y + height // 2), label, fill="black", anchor="lm")

    row(0, "Poppler screen", poppler(stream, page, 2))
    printed = subprocess.check_output(["pdftocairo", "-pdf", "-", "-"], input=stream)
    row(1, "Poppler print", poppler(printed, page, 2))
    screen = pdfium_page(stream, page, 2)
    printed_page = pdfium_page(stream, page, 2, printing=True)
    row(2, "PDFium screen", screen)
    row(3, "PDFium print", printed_page)
    if differs(screen, printed_page, threshold=PRINT_THRESHOLD):
        print(f"PDFium screen and print differ on {path.name} page {page}")
    row(4, "MuPDF screen", mupdf_page(stream, page, 2))
    sheet.save(path.with_suffix(".png"))


def appearances(directory):
    for mode, options in MODES.items():
        print(f"Rendering {mode} appearances", flush=True)
        for name, form, data, page, box in filled_cases(options):
            form.fill(data)
            assert_round_trip(form, data)
            output = form.read()
            assert_valid_appearances(output)
            render(directory / f"{name}-{mode}", output, page, box)
            if name == "existing":
                render(directory / f"untouched-{mode}", output, 2, (67, 95, 374, 126))

        hidden = Path(SAMPLES, "corpus/hidden_fields.pdf")
        output = PdfWrapper(hidden.read_bytes(), **options).read()
        assert_valid_appearances(output)
        render(directory / f"visibility-{mode}", output, 1, (66, 90, 278, 350))

    print("Rendering malformed inputs and their outputs", flush=True)
    for name, stream in malformed_cases():
        box = (68, 94, 375, 126)
        render(directory / f"{name}-input", stream, 2, box)
        for mode, options in MODES.items():
            form = PdfWrapper(stream, **options)
            assert_widgets_match_output(form)
            output = form.read()
            assert_valid_appearances(output)
            render(directory / f"{name}-{mode}", output, 2, box)


class ImageCase(NamedTuple):
    """An image fill, where it shows on the page and how it should look."""

    name: str
    # what the PDF checks compare the output with, and the form before filling
    # as written in the same mode, which the renderings compare it with
    template: bytes
    before: bytes
    after: bytes
    image: Path
    page: int = 1
    names: tuple[str, ...] = ("image_1",)
    draw: bool = False
    ratio: bool = False
    keeps_alpha: bool = True


def image_cases(options):
    """Yield the image fills of the image sheets in one appearance mode."""
    template = IMAGE_TEMPLATE.read_bytes()
    blank = PdfWrapper(template, **options).read()

    def fill(stream, image, draw=False, ratio=False, key="image_1"):
        form = PdfWrapper(stream, **options)
        form.widgets[key].draw_on_page = draw
        form.widgets[key].preserve_aspect_ratio = ratio
        return form.fill({key: str(image)})

    for name, image, draw, ratio in [
        ("button", GRADIENT, False, False),
        ("button-ratio", GRADIENT, False, True),
        ("button-transparent", TRANSPARENT, False, False),
        ("page", GRADIENT, True, False),
        ("page-ratio", GRADIENT, True, True),
    ]:
        after = fill(template, image, draw, ratio).read()
        yield ImageCase(name, template, blank, after, image, draw=draw, ratio=ratio)

    # Fill again after reopening, and fill Acrobat's save.
    first = fill(template, GRADIENT).read()
    after = fill(first, PORTRAIT, ratio=True).read()
    yield ImageCase("button-refill", template, blank, after, PORTRAIT, ratio=True)
    acrobat = ACROBAT_IMAGE.read_bytes()
    before = PdfWrapper(acrobat, **options).read()
    after = fill(acrobat, TRANSPARENT).read()
    yield ImageCase("acrobat-refill", template, before, after, TRANSPARENT)

    # The copy of the filled page that a merge names image_1-1, and one icon
    # shown by two widgets of different sizes.
    filled = fill(template, GRADIENT).pages[0]
    after = PdfArray([filled, filled]).merge().pdf.read()
    page = PdfWrapper(template, **options).pages[0]
    merged = PdfArray([page, page]).merge().pdf.read()
    yield ImageCase("button-copy", merged, merged, after, GRADIENT, 2, ("image_1-1",))
    sizes = with_repeated_widget(template, "image_1", 200, (115, 190))
    before = PdfWrapper(sizes, **options).read()
    yield ImageCase(
        "button-sizes", sizes, before, fill(sizes, GRADIENT).read(), GRADIENT
    )

    # A field that PyPDFForm creates has a border and no background. This one
    # is over the text on the page.
    field = Fields.ImageField("image_2", 1, 170, 260, width=230, height=150)
    created = PdfWrapper(template).bulk_create_fields([field]).read()
    before = PdfWrapper(created, **options).read()
    after = fill(created, GRADIENT, key="image_2").read()
    yield ImageCase("button-created", created, before, after, GRADIENT, 1, ("image_2",))


def image_area(width, height, size, case):
    """Where a widget of this size should show an image of this pixel size."""
    inset = 0 if case.draw else ICON_INSET
    x, y, width, height = inset, inset, width - 2 * inset, height - 2 * inset
    if case.ratio:
        scale = min(width / size[0], height / size[1])
        x += (width - size[0] * scale) / 2
        y += (height - size[1] * scale) / 2
        width, height = size[0] * scale, size[1] * scale
    return x, y, width, height


def case_widgets(pdf, case):
    """The widgets of the case's fields on its page."""
    page = pdf.pages[case.page - 1]
    return [
        each for each in page.get("/Annots", []) if get_full_name(each) in case.names
    ]


def image_widgets(stream, case):
    """Yield the page height, rectangle and characteristics of each widget."""
    with pikepdf.open(BytesIO(stream)) as pdf:
        top = float(pdf.pages[case.page - 1].mediabox[3])
        for annotation in case_widgets(pdf, case):
            x0, y0, x1, y1 = (float(each) for each in annotation.Rect)
            yield top, (x0, y0, x1, y1), annotation.get("/MK", {})


def check_buttons(case):
    """Check that each button is one that image_area and paint_button describe."""
    with pikepdf.open(BytesIO(case.before)) as pdf:
        for annotation in case_widgets(pdf, case):
            style = annotation.get("/BS", {})
            characteristics = annotation.get("/MK", {})
            # they place the icon ICON_INSET points inside the edges of an
            # upright button with a solid border one point wide, or none, and
            # paint its colors in gray or RGB
            assert style.get("/S", pikepdf.Name.S) == pikepdf.Name.S, (
                f"{case.name}: only a solid border is supported"
            )
            assert float(style.get("/W", 1)) == 1, (
                f"{case.name}: only a border one point wide is supported"
            )
            assert not characteristics.get("/IF", {}).get("/FB", False), (
                f"{case.name}: an icon that fits the full bounds isn't supported"
            )
            assert float(characteristics.get("/R", 0)) == 0, (
                f"{case.name}: only an upright button is supported"
            )
            for key in ("/BG", "/BC"):
                assert len(characteristics.get(key, [0])) in (1, 3), (
                    f"{case.name}: only a gray or RGB {key} is supported"
                )


def rgb(color):
    """Turn a gray or RGB color of a widget into Pillow's."""
    values = [round(255 * float(each)) for each in color]
    return tuple(values * 3 if len(values) == 1 else values)


def pixels(top, box):
    """Turn (x0, y0, x1, y1) on a page into a pixel box at 144 dpi."""
    x0, y0, x1, y1 = box
    return tuple(round(2 * each) for each in (x0, top - y1, x1, top - y0))


def touched(top, box):
    """The pixel box at 144 dpi of every pixel that (x0, y0, x1, y1) touches."""
    x0, y0, x1, y1 = box
    return (
        math.floor(2 * x0),
        math.floor(2 * (top - y1)),
        math.ceil(2 * x1),
        math.ceil(2 * (top - y0)),
    )


def check_image(case, options):
    """Check the PDF, as the tests do, before rendering it."""
    if not case.draw:
        check_buttons(case)
    with Image.open(case.image) as image:
        size = image.size
    for name in case.names:
        if case.draw:
            # The drawn cases have one widget.
            ((_, (x0, y0, x1, y1), _),) = image_widgets(case.template, case)
            area = image_area(x1 - x0, y1 - y0, size, case)
            assert_drawn_image(case.after, case.template, name, case.image, area)
        else:
            assert_image_button(
                case.after,
                case.template,
                name,
                case.image,
                lambda width, height: image_area(width, height, size, case),
                keeps_alpha=case.keeps_alpha,
            )
    fields = PdfWrapper(case.after).widgets
    assert all((name in fields) is not case.draw for name in case.names)
    with pikepdf.open(BytesIO(case.after)) as pdf:
        flag = pdf.Root.AcroForm.get("/NeedAppearances", False)
        assert bool(flag) is ("need_appearances" in options), "lost the setting"
    assert_valid_appearances(case.after)


def paint_button(image, top, rectangle, characteristics):
    """Paint the background and border of a button, which is one point or none."""
    left, upper, right, lower = pixels(top, rectangle)
    ImageDraw.Draw(image).rectangle(
        (left, upper, right - 1, lower - 1),
        fill=rgb(characteristics.BG) if "/BG" in characteristics else None,
        outline=rgb(characteristics.BC) if "/BC" in characteristics else None,
        width=2,
    )


def expected_image(case, background, shown):
    """Paint the image over the page without the fields where it should show."""
    expected = background.convert("RGBA")
    with Image.open(case.image) as source:
        picture = source.convert("RGBA")
    if not case.keeps_alpha:
        picture.putalpha(255)
    for top, (x0, y0, x1, y1), characteristics in image_widgets(case.before, case):
        if not case.draw:
            if not shown:
                continue
            paint_button(expected, top, (x0, y0, x1, y1), characteristics)
        x, y, width, height = image_area(x1 - x0, y1 - y0, picture.size, case)
        box = pixels(top, (x0 + x, y0 + y, x0 + x + width, y0 + y + height))
        size = (box[2] - box[0], box[3] - box[1])
        expected.alpha_composite(picture.resize(size, reducing_gap=3), box[:2])
    return expected.convert("RGB")


IMAGE_PATHS = {
    "Poppler screen": lambda stream, page: poppler(stream, page, 2),
    "Poppler print": lambda stream, page: poppler(
        subprocess.check_output(["pdftocairo", "-pdf", "-", "-"], input=stream),
        page,
        2,
    ),
    "PDFium screen": lambda stream, page: pdfium_page(stream, page, 2),
    "PDFium print": lambda stream, page: pdfium_page(stream, page, 2, printing=True),
    "MuPDF screen": lambda stream, page: mupdf_page(stream, page, 2),
    "Poppler hidden": lambda stream, page: poppler(stream, page, 2, False),
    "PDFium hidden": lambda stream, page: pdfium_page(
        stream, page, 2, annotations=False
    ),
    "MuPDF hidden": lambda stream, page: mupdf_page(stream, page, 2, False),
}


def mean_difference(image, expected, boxes):
    """Average the channel differences in the boxes, from 0 to 255."""
    total = area = 0
    for box in boxes:
        stat = ImageStat.Stat(
            ImageChops.difference(image.crop(box), expected.crop(box))
        )
        size = (box[2] - box[0]) * (box[3] - box[1])
        total += sum(stat.mean) / len(stat.mean) * size
        area += size
    return total / area


def changed_outside(before, after, boxes):
    """Tell whether any pixel outside the pixel boxes changed."""
    if before.size != after.size:
        return True
    masked = [before.copy(), after.copy()]
    for image in masked:
        for left, upper, right, lower in boxes:
            # Pillow includes the right and lower edges of a rectangle.
            ImageDraw.Draw(image).rectangle(
                (left, upper, right - 1, lower - 1), fill="black"
            )
    return ImageChops.difference(*masked).getbbox() is not None


def render_image(case):
    """Crop each rendering path and compare it with the expected picture.

    Return the crops, the difference inside the fields for each path, and the
    paths that changed anything outside them.
    """
    widgets = list(image_widgets(case.before, case))
    top = widgets[0][0]
    boxes = [pixels(top, box) for _, box, _ in widgets]
    fields = [touched(top, box) for _, box, _ in widgets]
    left, bottom, right, upper = (
        function(box[index] for _, box, _ in widgets)
        for function, index in ((min, 0), (min, 1), (max, 2), (max, 3))
    )
    crop = pixels(top, (left - 8, bottom - 8, right + 8, upper + 8))

    background = poppler(case.before, case.page, 2, annotations=False)
    shown = expected_image(case, background, shown=True)
    hidden = shown if case.draw else expected_image(case, background, shown=False)
    crops, differences, changed = {"Expected": shown.crop(crop)}, {}, []
    for label, render_path in IMAGE_PATHS.items():
        after = render_path(case.after, case.page)
        expected = hidden if label.endswith("hidden") else shown
        differences[label] = mean_difference(after, expected, boxes)
        if changed_outside(render_path(case.before, case.page), after, fields):
            changed.append(label)
        crops[label] = after.crop(crop)
    return crops, differences, changed


def save_sheet(path, columns):
    """Save the crops with a column for each mode and a row for each path.

    The rows are in the order of the first column's crops.
    """
    labels = list(next(iter(columns.values())))
    width, height = next(iter(columns.values()))[labels[0]].size
    sheet = Image.new(
        "RGB",
        (130 + len(columns) * (width + 2), 24 + len(labels) * (height + 2)),
        "#eeeeee",
    )
    draw = ImageDraw.Draw(sheet)
    for index, label in enumerate(labels):
        y = 24 + index * (height + 2)
        draw.text((8, y + height // 2), label, fill="black", anchor="lm")
    for column, (mode, crops) in enumerate(columns.items()):
        x = 130 + column * (width + 2)
        draw.text((x + width // 2, 12), mode, fill="black", anchor="mm")
        for index, label in enumerate(labels):
            sheet.paste(crops[label], (x, 24 + index * (height + 2)))
    sheet.save(path)


def compare_images(directory, report, name, cases):
    """Save the sheet and PDFs of one image fill in each mode and report it."""
    columns, differences, changed = {}, {}, []
    for mode, case in cases.items():
        directory.joinpath(f"{name}-{mode}.pdf").write_bytes(case.after)
        columns[mode], differences[mode], paths = render_image(case)
        changed += [f"{path} ({mode})" for path in paths]
    save_sheet(directory / f"{name}.png", columns)

    print(name, file=report)
    print(f"    {'':16}" + "".join(f"{mode:>11}" for mode in cases), file=report)
    for label in IMAGE_PATHS:
        values = "".join(f"{differences[mode][label]:11.1f}" for mode in cases)
        print(f"    {label:16}{values}", file=report)
    print(
        f"    Changed outside the field: {', '.join(changed) or 'nothing'}", file=report
    )


def image_fields(directory):
    """Render each image fill in each mode next to the picture it should show."""
    directory = directory / "images"
    directory.mkdir()
    template = IMAGE_TEMPLATE.read_bytes()
    reference = ImageCase(
        "acrobat",
        template,
        template,
        ACROBAT_IMAGE.read_bytes(),
        GRADIENT,
        keeps_alpha=False,
    )
    check_image(reference, {})
    cases = {"acrobat": {"input": reference}}
    for mode, options in MODES.items():
        print(f"Filling image fields with {mode} appearances", flush=True)
        for case in image_cases(options):
            check_image(case, options)
            cases.setdefault(case.name, {})[mode] = case
    with (directory / "images.txt").open("w", encoding="utf-8") as report:
        print(
            "Average difference from the expected picture inside the fields, "
            "from 0 to 255. The hidden rows of a button compare the page with "
            "the page without the button, so 0 means the button disappeared.",
            file=report,
        )
        for name, columns in cases.items():
            print("Rendering", name, flush=True)
            compare_images(directory, report, name, columns)


def compare_corpus(directory):
    """Report every changed screen page. A difference calls for visual review."""
    engines = {"Poppler": poppler, "PDFium": pdfium_page, "MuPDF": mupdf_page}
    with (directory / "corpus.txt").open("w", encoding="utf-8") as report:
        for index, entry in enumerate(load_manifest()["samples"], 1):
            print("Comparing", entry["path"], flush=True)
            source = Path(sample_path(entry)).read_bytes()
            output = PdfWrapper(source).read()
            assert_valid_appearances(output)
            pages = entry["read"]["pages"]
            with pikepdf.open(BytesIO(output)) as pdf:
                assert len(pdf.pages) == pages
            print(entry["path"], file=report)
            for name, engine in engines.items():
                changed = []
                for page in range(1, pages + 1):
                    before = engine(source, page, 1)
                    after = engine(output, page, 1)
                    if differs(before, after):
                        changed.append(page)
                        path = (
                            directory
                            / "changes"
                            / f"{index}-{Path(entry['path']).stem}"
                        )
                        path.mkdir(parents=True, exist_ok=True)
                        before.save(path / f"{name}-{page}-before.png")
                        after.save(path / f"{name}-{page}-after.png")
                print(f"    {name} changed pages {changed}", file=report)


def main():
    if not __debug__:
        msg = "Run without Python optimization to enable the PDF checks."
        raise SystemExit(msg)
    for command in ("pdftoppm", "pdftocairo", "pdfsig"):
        if not shutil.which(command):
            msg = f"Install Poppler's {command} to run make viewers."
            raise SystemExit(msg)
        subprocess.run([command, "-v"], check=True)
    # imported here, since they import this module's renderers
    from scripts.signature_checks import find_openssl
    from scripts.viewer_signatures import signature_fields

    openssl = find_openssl()
    try:
        print("PDFium", import_module("pypdfium2").PDFIUM_INFO)
        print("MuPDF", import_module("pymupdf").VersionFitz)
    except ImportError as error:
        msg = "Install the development dependencies as described in docs/dev_intro.md."
        raise SystemExit(msg) from error

    TEMP.mkdir(exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="viewers-", dir=TEMP))
    print("Writing to", directory, flush=True)
    appearances(directory)
    image_fields(directory)
    signature_fields(directory, openssl)
    compare_corpus(directory)
    print("Review the PNGs, images/, signatures/ and corpus.txt in", directory)


if __name__ == "__main__":
    main()
