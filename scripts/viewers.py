# -*- coding: utf-8 -*-
"""Render the viewer matrix and compare corpus pages before and after read().

Run `make viewers` from the repository root. See docs/dev_test.md for the
optional dependencies and how to review the output.
"""

import shutil
import subprocess
import tempfile
from importlib import import_module
from io import BytesIO
from pathlib import Path

import pikepdf
from PIL import Image, ImageChops, ImageDraw

from PyPDFForm import Fields, PdfWrapper
from tests.support.builders import change_widgets
from tests.support.checks import (
    assert_round_trip,
    assert_valid_appearances,
    assert_widgets_match_output,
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


def poppler(stream, page, scale):
    command = [
        "pdftoppm",
        "-f",
        str(page),
        "-l",
        str(page),
        "-singlefile",
        "-r",
        str(72 * scale),
        "-",
    ]
    ppm = subprocess.check_output(command, input=stream)
    with Image.open(BytesIO(ppm)) as image:
        return image.convert("RGB")


def pdfium_page(stream, page, scale, printing=False):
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
        bitmap = widget_page.render(
            scale=scale,
            optimize_mode="print" if printing else None,
            may_draw_forms=not printing,
            draw_annots=not printing,
        )
        return bitmap.to_pil().convert("RGB")


def mupdf_page(stream, page, scale):
    mupdf = import_module("pymupdf")
    with mupdf.open(stream=stream, filetype="pdf") as doc:
        return doc[page - 1].get_pixmap(dpi=72 * scale).pil_image().convert("RGB")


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
    for command in ("pdftoppm", "pdftocairo"):
        if not shutil.which(command):
            msg = f"Install Poppler's {command} to run make viewers."
            raise SystemExit(msg)
        subprocess.run([command, "-v"], check=True)
    try:
        print("PDFium", import_module("pypdfium2").PDFIUM_INFO)
        print("MuPDF", import_module("pymupdf").VersionFitz)
    except ImportError as error:
        msg = "Install pypdfium2 and PyMuPDF as described in docs/dev_test.md."
        raise SystemExit(msg) from error

    TEMP.mkdir(exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="viewers-", dir=TEMP))
    print("Writing to", directory, flush=True)
    appearances(directory)
    compare_corpus(directory)
    print("Review the PNGs and corpus.txt in", directory)


if __name__ == "__main__":
    main()
