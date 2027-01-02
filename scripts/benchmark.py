"""
Measures complete PyPDFForm workflows, and compares two sets of measurements.

`run` measures each task in new Python processes. In each process, the first
run is cold, since the caches of the library are empty, and the next one is
warm. The worker task repeats in one process instead. Each run opens its
inputs, does its work, and writes its output to a file. Importing PyPDFForm
isn't timed. Each run except the worker's starts with a garbage collection,
which isn't timed either.

Each distinct output is reopened and checked by this checkout, outside the
measured process. The checks are assertions, so `run` stops if Python skips
them. A failed check stops the benchmark with exit status 1, and the output is
kept.

Before its first run, each measured process records how ReportLab encodes
ASCII85, which it uses for images: whether ASCII85 is on, whether the encoder
is ReportLab's Python code, rl_accel's extension or unknown, and which
rl_accel is installed, even if ReportLab doesn't use it. If two processes
differ, `run` stops with exit status 1.

`compare` shows what changed between two saved results. They must be from the
same machine, available CPUs, Python, dependencies, ASCII85 encoder, inputs,
settings, and tasks, and the encoder must be known. Otherwise, it stops with
exit status 1. It also checks the budgets, and exits with status 1 if one is
broken.

Usage:
    python scripts/benchmark.py run [--output FILE] [--source DIR]
        [--runs N] [--repeats N] [--task NAME ...]
    python scripts/benchmark.py compare BEFORE AFTER
"""

import argparse
import gc
import hashlib
import inspect
import json
import math
import os
import platform
import resource
import runpy
import shutil
import statistics
import subprocess
import sys
import time
from importlib import metadata
from io import BytesIO
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream, String

ROOT = Path(__file__).resolve().parent.parent
WORK_DIR = ROOT / "temp" / "benchmark_work"
INPUTS = WORK_DIR / "inputs"
OUTPUTS = WORK_DIR / "outputs"
SAMPLES = ROOT / "pdf_samples" / "input"
STYLED_FORM = SAMPLES / "scenario" / "issues" / "1087.pdf"
IMAGE_FORM = SAMPLES / "sample_template_with_image_field.pdf"
IMAGE = ROOT / "image_samples" / "sample_image.jpg"
IMAGE_FIELD = "image_1"
# how far inside the image field's edges its icon shows the image: twice the
# width of its border, which is 1 point when the field doesn't give it
ICON_INSET = 2
FONT = ROOT / "font_samples" / "LiberationSerif-Regular.ttf"
PACKAGES = ("cryptography", "fonttools", "pikepdf", "pillow", "pypdf", "reportlab")
# what the measured processes record of how ReportLab encodes ASCII85
ENCODER_KEYS = ("ascii85", "ascii85_encoder", "rl_accel")
ENCODER_NAMES = {
    "python": "Python encoder",
    "accelerated": "accelerated encoder",
    "unknown": "unknown encoder",
}

# the task that repeats in one process
WORKER = "worker"
EXTRACT_PAGES = (10, 50, 100)
MERGE_FORMS = (10, 100)
FIELDS_PER_PAGE = 10
LINES_PER_PAGE = 40
RENDER_SCALE = 2
TILES = 8
MAX_DIFFERENCE = 20
PLACEMENT_TOLERANCE = 0.05
FONT_SIZE = 9
FONT_COLOR = (0, 0, 1)
# the key of the subtype of an annotation or an XObject
SUBTYPE = "/Subtype"

# the metrics of a run, in the order they are shown
METRICS = {
    "seconds": "Time",
    "peak_bytes": "Peak memory",
    "resident_bytes": "Memory in use",
    "output_bytes": "Output size",
    "parses": "Parses",
    "writes": "Writes",
    "objects": "Objects",
    "fonts": "Fonts",
    "font_files": "Font files",
    "images": "Images",
    "forms": "Form XObjects",
}
MEMORY = ("peak_bytes", "resident_bytes")
# these vary between runs of the same code, and the others don't
VARYING = ("seconds", *MEMORY)
COUNTS = tuple(each for each in METRICS if each not in VARYING)

DEFAULT_RUNS = 5
DEFAULT_REPEATS = 50

# the budgets: how much a measurement may increase
TIME_BUDGET = 0.10
# the shortest tasks have higher limits
SHORT_TIME_BUDGETS = {
    "image_and_text": 0.15,
    "draw_image_and_text": 0.15,
    "extract_10": 0.20,
}
# the tasks that fill the image field, whose checks draw it with Poppler
IMAGE_TASKS = ("image_and_text", "draw_image_and_text")
MEMORY_BUDGET = 0.05
SIZE_BUDGET = 0.01
COUNT_BUDGET = 0.0


class ScriptError(Exception):
    """A failure that stops the script with exit status 1."""


# Inputs


def build_form(path, label, pages, get_name):
    """
    Writes a form with text and filled text fields on each page.

    It is built with pikepdf rather than PyPDFForm, so it doesn't depend on
    the measured code or the current time.
    """
    with pikepdf.new() as pdf:
        font = pdf.make_indirect(
            Dictionary(
                Type=Name.Font,
                Subtype=Name.Type1,
                BaseFont=Name.Helvetica,
                Encoding=Name.WinAnsiEncoding,
            )
        )
        fields = []
        for number in range(1, pages + 1):
            page = pdf.add_blank_page(page_size=(612, 792))
            lines = "\n".join(
                f"({label} page {number} line {line}) Tj 0 -10 Td"
                for line in range(LINES_PER_PAGE)
            )
            page.obj.Resources = Dictionary(Font=Dictionary(Helv=font))
            page.obj.Contents = pdf.make_stream(
                f"BT /Helv 8 Tf 60 740 Td\n{lines}\nET".encode()
            )
            annots = []
            for index in range(FIELDS_PER_PAGE):
                x, y = 60 + 250 * (index % 2), 60 + 25 * (index // 2)
                annots.append(
                    pdf.make_indirect(
                        Dictionary(
                            Type=Name.Annot,
                            Subtype=Name.Widget,
                            FT=Name.Tx,
                            T=String(get_name(number, index)),
                            V=String(get_value(label, number, index)),
                            DA=String("/Helv 12 Tf 0 g"),
                            Rect=Array([x, y, x + 200, y + 20]),
                            F=4,
                            P=page.obj,
                        )
                    )
                )
            page.obj.Annots = Array(annots)
            fields.extend(annots)
        pdf.Root.AcroForm = pdf.make_indirect(
            Dictionary(
                Fields=Array(fields),
                DR=Dictionary(Font=Dictionary(Helv=font)),
                DA=String("/Helv 12 Tf 0 g"),
            )
        )
        pdf.save(path, deterministic_id=True)


def get_value(label, page, index):
    """Returns the value of a field of a generated form."""
    return f"{label} page {page} value {index}"


def extract_field_name(page, index):
    """Returns a field name that is unique in its form."""
    return f"page_{page}_field_{index}"


def merge_field_name(_page, index):
    """Returns a field name that every merged form has."""
    return f"field_{index}"


def extract_input(pages):
    """Returns the path of the form that a page is extracted from."""
    return INPUTS / f"extract_{pages}.pdf"


def merge_input(index):
    """Returns the path of one of the merged forms."""
    return INPUTS / f"merge_{index}.pdf"


def build_inputs():
    """Writes the generated forms, and returns the checksum of every input."""
    INPUTS.mkdir(parents=True)
    for pages in EXTRACT_PAGES:
        build_form(extract_input(pages), "form", pages, extract_field_name)
    for index in range(max(MERGE_FORMS)):
        build_form(merge_input(index), f"form {index}", 1, merge_field_name)

    paths = [STYLED_FORM, IMAGE_FORM, IMAGE, FONT]
    paths += sorted(INPUTS.iterdir())
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


# Tasks, which run in the measured process


def get_fill_data(widgets, turn):
    """Returns a value for each text field, checkbox, and dropdown."""
    data = {}
    for key, widget in widgets.items():
        kind = type(widget).__name__
        if kind == "Text":
            # two characters, the shortest maximum length of the fields
            data[key] = f"{turn % 100:02d}"
        elif kind == "Checkbox":
            data[key] = True
        elif kind == "Dropdown":
            data[key] = 1 + turn % (len(widget.choices) - 1)
    return data


def set_style(pdf):
    """Sets the font, font size, and font color of the text fields of a form."""
    pdf.register_font("custom", str(FONT))
    for widget in pdf.widgets.values():
        if type(widget).__name__ == "Text":
            widget.font = "custom"
            widget.font_size = FONT_SIZE
            widget.font_color = FONT_COLOR


def style_fill_write(output, turn):
    """Styles the text fields of a form, fills its fields, and writes it."""
    from PyPDFForm import PdfWrapper

    pdf = PdfWrapper(str(STYLED_FORM))
    set_style(pdf)
    pdf.fill(get_fill_data(pdf.widgets, turn)).write(output)


def image_and_text(output, turn):
    """Fills an image field alongside text fields and checkboxes."""
    from PyPDFForm import PdfWrapper

    pdf = PdfWrapper(str(IMAGE_FORM))
    data = get_fill_data(pdf.widgets, turn)
    pdf.fill({**data, IMAGE_FIELD: str(IMAGE)}).write(output)


def draw_image_and_text(output, turn):
    """Fills an image field that draws its image on the page, as image_and_text."""
    from PyPDFForm import PdfWrapper

    pdf = PdfWrapper(str(IMAGE_FORM))
    pdf.widgets[IMAGE_FIELD].draw_on_page = True
    data = get_fill_data(pdf.widgets, turn)
    pdf.fill({**data, IMAGE_FIELD: str(IMAGE)}).write(output)


def extract(pages):
    """Returns the task that extracts the first page of a form."""

    def task(output, _turn):
        from PyPDFForm import PdfWrapper

        PdfWrapper(str(extract_input(pages))).pages[0].write(output)

    return task


def merge(count):
    """Returns the task that merges forms with colliding names and a custom font."""

    def task(output, _turn):
        from PyPDFForm import PdfArray, PdfWrapper

        forms = PdfArray()
        for index in range(count):
            pdf = PdfWrapper(str(merge_input(index)))
            set_style(pdf)
            forms.append(pdf)
        result = forms.merge()
        result.pdf.write(output)
        return result.names

    return task


def count_calls(calls, owner, name, key):
    """Counts the calls of a method."""
    method = getattr(owner, name)

    def counted(*args, **kwargs):
        calls[key] += 1
        return method(*args, **kwargs)

    setattr(owner, name, counted)


def read_status(key):
    """Returns a size in bytes from /proc/self/status, or None without it."""
    try:
        status = Path("/proc/self/status").read_text()
    except OSError:
        return None
    for line in status.splitlines():
        if line.startswith(f"{key}:"):
            return int(line.split()[1]) * 1024
    return None


def get_peak_memory():
    """Returns the peak memory of this process so far, in bytes."""
    # on Linux, ru_maxrss can be the peak of the parent process
    peak = read_status("VmHWM")
    if peak is None:
        # macOS gives bytes
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak


def get_encoder():
    """
    Returns how ReportLab encodes ASCII85 in this process.

    ReportLab uses rl_accel's extension when it can import it, and its own
    Python code otherwise. The encoder is the function that ReportLab's PDF
    objects call, which encode images, so an installed rl_accel that
    ReportLab couldn't import doesn't count. A function that replaced
    either one is unknown, even if it took its name before ReportLab
    imported it.
    """
    from reportlab import rl_config
    from reportlab.lib import rl_accel
    from reportlab.pdfbase import pdfdoc

    encoder = pdfdoc.asciiBase85Encode
    # None if importing it failed or was blocked
    extension = sys.modules.get("_rl_accel")
    # ReportLab defines its Python encoder only when the extension lacks one,
    # or when it tests the extension
    python = getattr(rl_accel, "_py_asciiBase85Encode", None)
    if (
        extension is not None
        and encoder is getattr(extension, "asciiBase85Encode", None)
        # the extension's own function, rather than one put in its place
        and inspect.isbuiltin(encoder)
        and encoder.__self__ is extension
    ):
        kind = "accelerated"
    # a function defined in rl_accel, rather than one put in its place
    elif encoder is python and getattr(encoder, "__globals__", None) is vars(rl_accel):
        kind = "python"
    else:
        kind = "unknown"
    try:
        version = metadata.version("rl_accel")
    except metadata.PackageNotFoundError:
        version = None
    return {
        "ascii85": bool(rl_config.useA85),
        "ascii85_encoder": kind,
        "rl_accel": version,
    }


def measure(name, source, runs):
    """
    Runs a task several times in this process and prints each run as JSON.

    The first line is ReportLab's ASCII85 encoder, found before any run.
    """
    import pypdf
    import reportlab.pdfgen.canvas

    import PyPDFForm

    package = Path(PyPDFForm.__file__).resolve().parent
    if package != source / "PyPDFForm":
        msg = f"measured {package} instead of {source / 'PyPDFForm'}"
        raise ScriptError(msg)
    print(json.dumps({"encoder": get_encoder()}), flush=True)

    calls = {"parses": 0, "writes": 0}
    # PdfWriter reads a stream with PdfReader, so that counts too
    count_calls(calls, pypdf.PdfReader, "__init__", "parses")
    count_calls(calls, pikepdf.Pdf, "open", "parses")
    count_calls(calls, pypdf.PdfWriter, "write", "writes")
    count_calls(calls, pikepdf.Pdf, "save", "writes")
    count_calls(calls, reportlab.pdfgen.canvas.Canvas, "save", "writes")

    task, _ = TASKS[name]
    for turn in range(runs):
        output = OUTPUTS / name / f"{turn}.pdf"
        # the cold and warm runs of a task use the same data, and the worker
        # new data each time
        turn_data = turn if name == WORKER else 0
        calls.update(parses=0, writes=0)
        if name != WORKER:
            # otherwise a collection that the imports or the last run made due
            # can land in this run, and the worker keeps the garbage that a
            # long-running process has
            gc.collect()
        start = time.perf_counter()
        details = task(str(output), turn_data)
        seconds = time.perf_counter() - start
        run = {
            "seconds": seconds,
            "peak_bytes": get_peak_memory(),
            "resident_bytes": read_status("VmRSS"),
            **calls,
        }
        print(
            json.dumps({"turn": turn_data, "run": run, "details": details}), flush=True
        )


# Checks, which run outside the measured process


def get_page_texts(stream):
    """Returns the text of each page."""
    from pypdf import PdfReader

    return [page.extract_text() for page in PdfReader(BytesIO(stream)).pages]


def get_pixels(image):
    """Returns a checksum of the size and pixels of an image."""
    pixels = image.convert("RGB").tobytes()
    return (*image.size, hashlib.sha256(pixels).hexdigest())


def walk_images(images, number, content, resources, matrix, forms=()):
    """
    Adds the page number, pixels, and placement of each image that a content
    stream paints, through the Form XObjects it paints, to a list, with the
    object numbers and generations of those Form XObjects, outermost first.
    """
    stack = []
    for instruction in pikepdf.parse_content_stream(content):
        operator = str(instruction.operator)
        if operator == "q":
            stack.append(matrix)
        elif operator == "Q" and stack:
            matrix = stack.pop()
        elif operator == "cm":
            values = [float(each) for each in instruction.operands]
            matrix = pikepdf.Matrix(*values) @ matrix
        elif operator == "Do":
            each = resources.XObject[str(instruction.operands[0])]
            if each.get(SUBTYPE) == Name.Image:
                pixels = get_pixels(pikepdf.PdfImage(each).as_pil_image())
                # the matrix that maps the unit square to the page
                placement = tuple(round(v, 2) for v in matrix.shorthand)
                images.append((number, pixels, placement, forms))
            else:
                values = [float(v) for v in each.get("/Matrix", [1, 0, 0, 1, 0, 0])]
                inner = each.get("/Resources", resources)
                matrix_inside = pikepdf.Matrix(*values) @ matrix
                inside = (*forms, each.objgen)
                walk_images(images, number, each, inner, matrix_inside, inside)


def get_drawn_images(stream):
    """Returns the page number, pixels, and placement of each image that is drawn."""
    images = []
    with pikepdf.Pdf.open(BytesIO(stream)) as pdf:
        for number, page in enumerate(pdf.pages, 1):
            resources = page.obj.get("/Resources", Dictionary())
            walk_images(images, number, page, resources, pikepdf.Matrix())
    # the object numbers differ between PDFs that draw the same
    return sorted(each[:3] for each in images)


def get_shown_images(stream, name):
    """
    Returns the page number, pixels, and placement of each image that the
    normal appearances of the widgets of a field paint on their pages, and
    whether the widget's icon paints it.

    An appearance's box, turned by its matrix, is mapped onto the widget's
    rectangle, as viewers draw it. The icon is the Form XObject in the
    widget's /MK/I, which paints an image when the appearance invokes it on
    the way to the image. It is None when /MK/I isn't a Form XObject that is
    an object of its own.
    """
    from tests.support import checks

    images = []
    with pikepdf.Pdf.open(BytesIO(stream)) as pdf:
        for number, page in enumerate(pdf.pages, 1):
            for annot in page.get("/Annots", []):
                if annot.get(SUBTYPE) != Name.Widget:
                    continue
                if checks.get_full_name(annot) != name:
                    continue
                normal = annot.AP.N
                values = [float(v) for v in normal.get("/Matrix", [1, 0, 0, 1, 0, 0])]
                matrix = pikepdf.Matrix(*values)
                x0, y0, x1, y1 = [float(each) for each in normal.BBox]
                corners = [matrix.transform((x, y)) for x in (x0, x1) for y in (y0, y1)]
                left = min(x for x, _ in corners)
                bottom = min(y for _, y in corners)
                width = max(x for x, _ in corners) - left
                height = max(y for _, y in corners) - bottom
                r0, s0, r1, s1 = [float(each) for each in annot.Rect]
                fit = pikepdf.Matrix(
                    abs(r1 - r0) / width,
                    0,
                    0,
                    abs(s1 - s0) / height,
                    min(r0, r1) - left * abs(r1 - r0) / width,
                    min(s0, s1) - bottom * abs(s1 - s0) / height,
                )
                icon = annot.get("/MK", Dictionary()).get("/I")
                if not (
                    isinstance(icon, Stream)
                    and icon.is_indirect
                    and icon.get(SUBTYPE) == Name.Form
                ):
                    icon = None
                found = []
                walk_images(found, number, normal, normal.Resources, matrix @ fit)
                images.extend(
                    (*each[:3], icon is not None and icon.objgen in each[3])
                    for each in found
                )
    return sorted(images)


def get_visible_difference(stream, number, box, image):
    """
    Returns how much a box of a page differs from an image when Poppler draws
    the page, from 0 to 255.

    The box is compared in tiles and the worst one counts, so hiding a part of
    the image isn't averaged away.
    """
    from PIL import Image, ImageChops

    result = subprocess.run(
        ["pdftoppm", "-png", "-singlefile", "-r", str(72 * RENDER_SCALE)]
        + ["-f", str(number), "-l", str(number), "-"],
        input=stream,
        capture_output=True,
        check=True,
    )
    with pikepdf.Pdf.open(BytesIO(stream)) as pdf:
        page_left, _, _, page_top = [
            float(each) for each in pdf.pages[number - 1].mediabox
        ]
    left, bottom, right, top = box
    # without the edges, whose pixels are partly outside the image
    area = (
        round((left - page_left) * RENDER_SCALE) + 1,
        round((page_top - top) * RENDER_SCALE) + 1,
        round((right - page_left) * RENDER_SCALE) - 1,
        round((page_top - bottom) * RENDER_SCALE) - 1,
    )
    with Image.open(BytesIO(result.stdout)) as page:
        drawn = page.convert("RGB").crop(area)
    expected = image.convert("RGB").resize(drawn.size, Image.Resampling.BOX)
    difference = ImageChops.difference(drawn, expected).convert("L")
    tiles = difference.resize((TILES, TILES), Image.Resampling.BOX)
    return max(tiles.tobytes())


def get_fonts(stream):
    """Returns the base font of each font that the fields of a form can use."""
    with pikepdf.Pdf.open(BytesIO(stream)) as pdf:
        fonts = pdf.Root.AcroForm.DR.Font
        return {str(key): str(font.BaseFont) for key, font in fonts.items()}


def check_style(stream, widgets):
    """Checks that widgets read from an output have the styles that were set."""
    from fontTools.ttLib import TTFont

    with TTFont(FONT) as font:
        name = font["name"].getDebugName(6)
    fonts = get_fonts(stream)
    assert widgets
    for widget in widgets:
        assert fonts[widget.font] == f"/{name}", (widget.name, widget.font, fonts)
        assert widget.font_size == FONT_SIZE, (widget.name, widget.font_size)
        assert widget.font_color == FONT_COLOR, (widget.name, widget.font_color)


def get_widgets(stream):
    """Returns the page number, name, type, flags, and box of each widget, sorted."""
    from tests.support import checks

    def inherited(field, key):
        while field is not None:
            if key in field:
                return field[key]
            field = field.get("/Parent")
        return None

    widgets = []
    with pikepdf.Pdf.open(BytesIO(stream)) as pdf:
        for number, page in enumerate(pdf.pages, 1):
            for annot in page.get("/Annots", []):
                if annot.get(SUBTYPE) != Name.Widget:
                    continue
                widgets.append(
                    (
                        number,
                        checks.get_full_name(annot),
                        str(inherited(annot, "/FT")),
                        int(inherited(annot, "/Ff") or 0),
                        int(annot.get("/F", 0)),
                        tuple(round(float(each), 2) for each in annot.Rect),
                    )
                )
    return sorted(widgets)


def get_names(widgets):
    """Returns the full names of widgets."""
    return {name for _, name, *_ in widgets}


def check_fields(stream, widgets):
    """Checks that an output has these widgets and that its catalog lists them."""
    from tests.support import checks

    assert get_widgets(stream) == sorted(widgets)
    checks.assert_page_ownership(stream)
    checks.assert_catalog_fields(stream, get_names(widgets))
    checks.assert_valid_appearances(stream)


def check_filled(before, stream, data, removed=()):
    """Checks that only the values and styles of fields changed."""
    from PyPDFForm import PdfWrapper
    from tests.support import checks

    reopened = PdfWrapper(stream)
    for key, value in data.items():
        assert reopened.data[key] == value, (key, reopened.data[key], value)
    widgets = get_widgets(before)
    check_fields(stream, [each for each in widgets if each[1] not in removed])
    checks.assert_annotations_preserved(before, stream, get_names(widgets))
    assert get_page_texts(stream) == get_page_texts(before)
    return reopened


def check_styled(stream, turn, _details):
    """Checks a styled and filled form."""
    from PyPDFForm import PdfWrapper

    before = STYLED_FORM.read_bytes()
    template = PdfWrapper(before)
    reopened = check_filled(before, stream, get_fill_data(template.widgets, turn))
    assert list(reopened.widgets) == list(template.widgets)
    assert get_drawn_images(stream) == get_drawn_images(before)
    widgets = reopened.widgets.values()
    check_style(stream, [w for w in widgets if type(w).__name__ == "Text"])


def check_placed_image(stream, page, box, placement, pixels):
    """
    Checks an image that a page paints in a box, from the left, bottom, right,
    and top of the box, the image's placement, and its pixels.

    The image covers the box, isn't turned or mirrored, has the pixels of the
    image file, and can be seen when Poppler draws the page.
    """
    from PIL import Image

    left, bottom, right, top = box
    expected = (right - left, 0, 0, top - bottom, left, bottom)
    assert all(
        abs(actual - each) <= PLACEMENT_TOLERANCE
        for actual, each in zip(placement, expected, strict=True)
    ), (placement, expected)
    # clips, other content, and layers can hide an image that is painted
    with Image.open(IMAGE) as image:
        assert pixels == get_pixels(image)
        difference = get_visible_difference(stream, page, box, image)
    assert difference <= MAX_DIFFERENCE, difference


def check_image(stream, turn, _details):
    """Checks a form whose image field shows an image, filled with text fields."""
    from PyPDFForm import PdfWrapper

    before = IMAGE_FORM.read_bytes()
    data = get_fill_data(PdfWrapper(before).widgets, turn)
    # the image field stays, without a value, and the pages draw what they drew
    check_filled(before, stream, {**data, IMAGE_FIELD: None})
    assert get_drawn_images(stream) == get_drawn_images(before)
    ((page, *_, field_box),) = [e for e in get_widgets(before) if e[1] == IMAGE_FIELD]
    ((number, pixels, placement, from_icon),) = get_shown_images(stream, IMAGE_FIELD)
    assert number == page
    # what Poppler shows is the icon, so a later fill can replace it
    assert from_icon, "the normal appearance doesn't paint the image with the icon"
    # the icon is stretched to the icon area, inside the field's border
    left, bottom, right, top = field_box
    box = (left + ICON_INSET, bottom + ICON_INSET, right - ICON_INSET, top - ICON_INSET)
    check_placed_image(stream, page, box, placement, pixels)


def check_drawn_image(stream, turn, _details):
    """Checks a form with an image drawn on the page and text fields."""
    from PyPDFForm import PdfWrapper

    before = IMAGE_FORM.read_bytes()
    data = get_fill_data(PdfWrapper(before).widgets, turn)
    # the image is drawn on the page in place of its field
    check_filled(before, stream, data, {IMAGE_FIELD})
    ((page, *_, field_box),) = [e for e in get_widgets(before) if e[1] == IMAGE_FIELD]
    drawn = get_drawn_images(stream)
    for each in get_drawn_images(before):
        drawn.remove(each)
    ((number, pixels, placement),) = drawn
    assert number == page
    # the image is stretched to the field's bounds
    check_placed_image(stream, page, field_box, placement, pixels)


def check_extracted(pages):
    """Returns the check of a page extracted from a form."""

    def check(stream, _turn, _details):
        from PyPDFForm import PdfWrapper
        from tests.support import checks

        before = extract_input(pages).read_bytes()
        assert PdfWrapper(stream).data == {
            extract_field_name(1, index): get_value("form", 1, index)
            for index in range(FIELDS_PER_PAGE)
        }
        check_fields(stream, [each for each in get_widgets(before) if each[0] == 1])
        assert get_page_texts(stream) == get_page_texts(before)[:1]
        markers = [
            marker
            for number in range(2, pages + 1)
            for marker in (f"form page {number} ", f"page_{number}_field")
        ]
        assert not checks.get_retained_content(stream, markers)

    return check


def check_merged(count):
    """Returns the check of a merged form."""

    def check(stream, _turn, names):
        from PyPDFForm import PdfWrapper

        data = {}
        widgets = []
        texts = []
        for index in range(count):
            before = merge_input(index).read_bytes()
            texts += get_page_texts(before)
            for _, name, *rest in get_widgets(before):
                widgets.append((index + 1, names[index][name], *rest))
            for field in range(FIELDS_PER_PAGE):
                key = names[index][merge_field_name(1, field)]
                data[key] = get_value(f"form {index}", 1, field)
        # the colliding names were renamed apart
        assert len(data) == count * FIELDS_PER_PAGE
        reopened = PdfWrapper(stream)
        assert reopened.data == data
        check_style(stream, list(reopened.widgets.values()))
        check_fields(stream, widgets)
        assert get_page_texts(stream) == texts

    return check


def describe_output(stream):
    """Returns the object and resource counts of a PDF."""
    font_files = set()
    counts = {"objects": 0, "fonts": 0, "font_files": 0, "images": 0, "forms": 0}
    with pikepdf.Pdf.open(BytesIO(stream)) as pdf:
        for obj in pdf.objects:
            counts["objects"] += 1
            if isinstance(obj, Stream):
                subtype = obj.get(SUBTYPE)
                counts["images"] += subtype == Name.Image
                counts["forms"] += subtype == Name.Form
            elif isinstance(obj, Dictionary):
                counts["fonts"] += obj.get("/Type") == Name.Font
                for key in ("/FontFile", "/FontFile2", "/FontFile3"):
                    if key in obj:
                        font_files.add(obj[key].objgen)
    counts["font_files"] = len(font_files)
    return {"output_bytes": len(stream), **counts}


# each task, and the check of its outputs
TASKS = {
    "style_fill_write": (style_fill_write, check_styled),
    "image_and_text": (image_and_text, check_image),
    "draw_image_and_text": (draw_image_and_text, check_drawn_image),
    **{
        f"extract_{each}": (extract(each), check_extracted(each))
        for each in EXTRACT_PAGES
    },
    **{f"merge_{each}": (merge(each), check_merged(each)) for each in MERGE_FORMS},
    WORKER: (style_fill_write, check_styled),
}


# Running


def get_cpu():
    """Returns the model of the processor."""
    if sys.platform == "darwin":
        return subprocess.run(
            ["sysctl", "-n", "machdep.cpu.brand_string"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    for line in Path("/proc/cpuinfo").read_text().splitlines():
        if line.startswith("model name"):
            return line.split(":", 1)[1].strip()
    return platform.machine()


def get_cpu_affinity():
    """Returns the CPUs that this process can run on, or None if unknown."""
    if not hasattr(os, "sched_getaffinity"):
        return None
    return sorted(os.sched_getaffinity(0))


def get_cpu_limit():
    """Returns how many CPUs a container or other cgroup allows, or None."""
    try:
        groups = Path("/proc/self/cgroup").read_text().splitlines()
    except OSError:
        return None
    limits = []
    for group in groups:
        _, controllers, path = group.split(":", 2)
        found = get_cgroup_directory(controllers, path)
        if found is None:
            continue
        root, directory = found
        # a parent's limit applies too, and a container may not show the path
        for each in (directory, *directory.parents):
            if not each.is_relative_to(root):
                break
            limit = read_cpu_limit(each, bool(controllers))
            if limit is not None:
                limits.append(limit)
    return min(limits, default=None)


def get_cgroup_directory(controllers, path):
    """Returns the root and directory of a cgroup with CPU limits, or None."""
    root = Path("/sys/fs/cgroup")
    if controllers:
        if "cpu" not in controllers.split(","):
            return None
        # version 1 has a directory for the controllers
        root = root / controllers if (root / controllers).is_dir() else root / "cpu"
    return root, root / path.lstrip("/")


def read_cpu_limit(directory, version_1):
    """Returns the CPUs a cgroup directory allows, or None if it sets no limit."""
    try:
        if version_1:
            quota = (directory / "cpu.cfs_quota_us").read_text().strip()
            period = (directory / "cpu.cfs_period_us").read_text().strip()
        else:
            quota, period = (directory / "cpu.max").read_text().split()
    except OSError:
        return None
    if quota in ("max", "-1"):
        return None
    return int(quota) / int(period)


def get_environment():
    """Returns what must be the same for two results to be compared."""
    zlib_info = runpy.run_path(str(ROOT / "scripts" / "check_zlib.py"))["zlib_info"]()
    return {
        "python": f"{platform.python_implementation()} {platform.python_version()}",
        "platform": f"{platform.system()}-{platform.machine()}",
        "cpu": get_cpu(),
        "cpu_count": os.cpu_count(),
        "cpu_affinity": get_cpu_affinity(),
        "cpu_limit": get_cpu_limit(),
        "memory_bytes": os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"),
        "zlib": f"{zlib_info['zlib_backend']} {zlib_info['zlib_runtime_version']}",
        "qpdf": pikepdf.__libqpdf_version__,
        **{name: metadata.version(name) for name in PACKAGES},
    }


def get_source(source):
    """Returns which code was measured."""

    def git(*args):
        result = subprocess.run(
            ["git", "-C", str(source), *args],
            capture_output=True,
            text=True,
            check=False,
        )
        return result.stdout.strip() if result.returncode == 0 else None

    return {
        "commit": git("rev-parse", "HEAD"),
        "changed": bool(git("status", "--porcelain", "--", "PyPDFForm")),
    }


def run_process(name, source, runs):
    """
    Measures runs of a task in a new process, then checks each output.

    Returns the process's ASCII85 encoder and its runs.
    """
    output_dir = OUTPUTS / name
    shutil.rmtree(output_dir, ignore_errors=True)
    output_dir.mkdir(parents=True)
    result = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).resolve()),
            "measure",
            name,
            str(source),
            str(runs),
        ],
        capture_output=True,
        text=True,
        check=False,
        cwd=source,
        env={**os.environ, "PYTHONPATH": str(source)},
    )
    if result.returncode != 0:
        msg = f"{name} failed:\n{result.stderr}"
        raise ScriptError(msg)

    _, check = TASKS[name]
    samples = []
    checked = {}
    first, *lines = result.stdout.splitlines()
    encoder = json.loads(first)["encoder"]
    for line in lines:
        each = json.loads(line)
        output = output_dir / f"{len(samples)}.pdf"
        stream = output.read_bytes()
        # everything the check is given, so nothing unchecked is reused
        details = json.dumps(each["details"], sort_keys=True)
        key = hashlib.sha256(stream).hexdigest(), each["turn"], details
        if key not in checked:
            try:
                check(stream, each["turn"], each["details"])
            except Exception as error:
                msg = (
                    f"{name} run {len(samples) + 1} failed its check: "
                    f"{error!r}\nThe output is {output}."
                )
                raise ScriptError(msg) from error
            checked[key] = describe_output(stream)
        samples.append({**each["run"], **checked[key]})
        output.unlink()
    return encoder, samples


def check_same_encoder(first, process, encoder):
    """Stops the script if a process encoded ASCII85 unlike the first one."""
    first_process, first_encoder = first
    if encoder != first_encoder:
        msg = (
            "the measured processes encoded ASCII85 differently, so their runs "
            f"can't be compared:\n* {first_process}: {describe_encoder(first_encoder)}"
            f"\n* {process}: {describe_encoder(encoder)}\n"
            "Keep how ReportLab encodes ASCII85 the same for the whole run, "
            "then measure again."
        )
        raise ScriptError(msg)


def run(args):
    """Measures the tasks and saves the results."""
    if not __debug__:
        # the checks of the outputs are assertions
        msg = (
            "the checks need Python's assertions, so "
            "unset PYTHONOPTIMIZE and run Python without -O or -OO"
        )
        raise ScriptError(msg)
    source = args.source.resolve()
    output = args.output.resolve()
    names = args.task or list(TASKS)
    if output.is_relative_to(WORK_DIR):
        msg = f"{WORK_DIR} is emptied by each run, so save the results elsewhere"
        raise ScriptError(msg)
    image_tasks = [each for each in IMAGE_TASKS if each in names]
    if image_tasks and shutil.which("pdftoppm") is None:
        verb = "need" if len(image_tasks) > 1 else "needs"
        msg = f"{' and '.join(image_tasks)} {verb} pdftoppm, which is part of Poppler"
        raise ScriptError(msg)
    shutil.rmtree(WORK_DIR, ignore_errors=True)
    results = {
        "environment": get_environment(),
        "source": get_source(source),
        # so results measured without the collection before each run can't
        # be compared with these
        "settings": {
            "runs": args.runs,
            "repeats": args.repeats,
            "collect_garbage": True,
        },
        "inputs": build_inputs(),
        "tasks": {},
    }
    # each measured process, and how it encoded ASCII85
    encoders = []
    for name in names:
        print(f"Measuring {name}", flush=True)
        processes = []
        turns = [args.repeats] if name == WORKER else [2] * args.runs
        for number, runs in enumerate(turns, 1):
            encoder, samples = run_process(name, source, runs)
            encoders.append((f"{name} process {number}", encoder))
            check_same_encoder(encoders[0], *encoders[-1])
            processes.append(samples)
        results["tasks"][name] = {
            "cold": [samples[0] for samples in processes],
            "warm": [each for samples in processes for each in samples[1:]],
        }
    # every process encoded ASCII85 as the first one did
    _, encoder = encoders[0]
    results["environment"].update(encoder)
    shutil.rmtree(WORK_DIR)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(results, indent=2) + "\n")
    print(format_results(results))
    print(f"\nReportLab: {describe_encoder(encoder)}")
    print(f"Results: {output}")


# Reporting


def format_value(metric, value):
    """Formats a value of a metric."""
    if metric == "seconds":
        return f"{value:.3f} s"
    if metric in MEMORY:
        return f"{value / 1024**2:.1f} MiB"
    return f"{value:,.0f}"


def get_values(samples, metric):
    """Returns the values that were measured for a metric."""
    return [each[metric] for each in samples if each[metric] is not None]


def summarize(metric, values):
    """
    Returns the value that stands for several runs, and that budgets check.

    Time and memory vary, so it is their median. Anything else is the same in
    each run, so it is the highest, and any run that differs counts.
    """
    return statistics.median(values) if metric in VARYING else max(values)


def format_samples(samples, metric):
    """Formats the value that stands for several runs, and their range."""
    values = get_values(samples, metric)
    if not values:
        return "n/a"
    summary = format_value(metric, summarize(metric, values))
    low, high = (format_value(metric, each) for each in (min(values), max(values)))
    return summary if low == high else f"{summary} ({low} to {high})"


def get_worker_memory(results, metric):
    """
    Returns the memory of the worker after its last run, and its growth since
    run 2, or None if it wasn't measured.

    The runs follow each other in one process, so their range hides a trend.
    Run 2 is the first one with warm caches.
    """
    if WORKER not in results["tasks"]:
        return None
    values = get_values(results["tasks"][WORKER]["warm"], metric)
    return (values[-1], values[-1] - values[0]) if values else None


def format_worker_memory(results):
    """Formats the memory of the worker across its runs as a Markdown table."""
    lines = []
    for metric in MEMORY:
        memory = get_worker_memory(results, metric)
        if memory:
            last, growth = (format_value(metric, each) for each in memory)
            lines.append(f"| {METRICS[metric]} | {last} | {growth} |")
    if lines:
        lines[:0] = [
            "",
            f"| `{WORKER}` | Last run | Growth since run 2 |",
            "| --- | ---: | ---: |",
        ]
    return lines


def format_results(results):
    """Formats results as Markdown tables."""
    lines = []
    for metrics in (VARYING, COUNTS):
        titles = ["Task", "Cache", "Runs", *(METRICS[each] for each in metrics)]
        lines += ["", f"| {' | '.join(titles)} |"]
        lines.append(f"| --- | --- |{' ---: |' * (len(metrics) + 1)}")
        for name, conditions in results["tasks"].items():
            for condition, samples in conditions.items():
                cells = [format_samples(samples, each) for each in metrics]
                cells = [f"`{name}`", condition, str(len(samples)), *cells]
                lines.append(f"| {' | '.join(cells)} |")
    return "\n".join(lines + format_worker_memory(results))


def add_amounts(label, amounts):
    """Adds amounts to a label, such as `higher (+1.0 MiB, +5.0%)`."""
    return f"{label} ({', '.join(amounts)})" if amounts else label


def format_change(old, new, amounts):
    """Words how a value changed, with the amounts if there are any."""
    return add_amounts("higher" if new > old else "lower", amounts)


def is_at_limit(old, new, budget):
    """Returns whether a measurement increased by exactly its budget."""
    return math.isclose(new, old * (1 + budget))


def get_percent(old, new, budget):
    """
    Returns a change in percent in a list, which is empty if there is none.

    It has more digits when it would otherwise look the same as its budget.
    """
    if not old:
        return []
    change = (new - old) / old
    digits = 1
    if budget is not None and not is_at_limit(old, new, budget):
        while f"{change:+.{digits}%}" == f"{budget:+.{digits}%}":
            digits += 1
    return [f"{change:+.{digits}%}"]


def get_budget(name, condition, metric):
    """Returns how much a measurement may increase, or None if it has no budget."""
    if metric == "output_bytes":
        return SIZE_BUDGET
    if metric not in VARYING:
        return COUNT_BUDGET
    if name == WORKER and condition == "cold":
        return None  # only one run
    if metric == "seconds":
        return SHORT_TIME_BUDGETS.get(name, TIME_BUDGET)
    if metric == "resident_bytes" and name != WORKER:
        return None  # moves too much by chance
    return MEMORY_BUDGET


def is_broken(old, new, budget):
    """Returns whether a measurement increased by more than its budget."""
    if budget is None:
        return False
    # an increase of exactly the budget is allowed
    return new > old * (1 + budget) and not is_at_limit(old, new, budget)


def format_budget(broken, budget):
    """Words whether a budget is met."""
    if budget is None:
        return "none"
    limit = f"+{budget:.0%}" if budget else "no increase"
    return f"{limit}: {'broken' if broken else 'met'}"


def describe_change(metric, before, after, one_process, budget):
    """Describes how a metric changed, or returns None if it didn't."""
    old, new = summarize(metric, before), summarize(metric, after)
    varies = metric in VARYING
    if not varies and sorted(before) == sorted(after):
        return None
    percent = get_percent(old, new, budget)
    # the runs of one process aren't independent, so they don't show variation
    overlap = max(before) >= min(after) and max(after) >= min(before)
    if varies and not one_process and overlap:
        return add_amounts("within variation", percent)
    if old != new:
        change = format_change(old, new, percent)
    else:
        change = "same median" if varies else "same highest run"
    return f"{change}, one process" if varies and one_process else change


def compare_worker_memory(before, after):
    """Yields the rows that compare the memory of the worker across its runs."""
    for metric in MEMORY:
        old_memory = get_worker_memory(before, metric)
        new_memory = get_worker_memory(after, metric)
        if old_memory is None or new_memory is None:
            continue
        for index, title in enumerate(("last run", "growth since run 2")):
            old, new = old_memory[index], new_memory[index]
            # the last run includes the growth
            budget = get_budget(WORKER, "warm", metric) if index == 0 else None
            # a percentage of growth says little, since growth can be near zero
            change = describe_memory_change(metric, old, new, budget, index == 0)
            broken = is_broken(old, new, budget)
            cells = [
                f"`{WORKER}`",
                "warm",
                f"{METRICS[metric]}, {title}",
                format_value(metric, old),
                format_value(metric, new),
                change,
                format_budget(broken, budget),
            ]
            yield cells, broken


def describe_memory_change(metric, old, new, budget, with_percent):
    """Returns how the worker's memory changed across its runs."""
    if old == new:
        return "same"
    sign = "+" if new > old else "-"
    amounts = [f"{sign}{format_value(metric, abs(new - old))}"]
    if with_percent:
        amounts += get_percent(old, new, budget)
    return f"{format_change(old, new, amounts)}, one process"


def compare_task(name, before, after):
    """Yields the rows that compare a task, and whether each breaks a budget."""
    worker = name == WORKER
    for condition, old in before["tasks"][name].items():
        new = after["tasks"][name][condition]
        for metric, title in METRICS.items():
            if worker and condition == "warm" and metric in MEMORY:
                continue  # compared across the runs instead
            olds, news = get_values(old, metric), get_values(new, metric)
            if not (olds and news):
                continue
            budget = get_budget(name, condition, metric)
            change = describe_change(metric, olds, news, worker, budget)
            if not change:
                continue
            broken = is_broken(summarize(metric, olds), summarize(metric, news), budget)
            cells = [format_samples(each, metric) for each in (old, new)]
            cells = [f"`{name}`", condition, title, *cells, change]
            yield [*cells, format_budget(broken, budget)], broken
    if worker:
        yield from compare_worker_memory(before, after)


def format_source(source):
    """Formats which code was measured."""
    commit = source["commit"][:8] if source["commit"] else "unknown commit"
    return f"{commit}, with local changes" if source["changed"] else commit


def format_environment(environment):
    """Formats the environment of results in one line."""
    return ", ".join(f"{key} {value}" for key, value in environment.items())


def describe_encoder(encoder):
    """Describes how a process encoded ASCII85 in one line."""
    version = encoder["rl_accel"]
    if version is None:
        accelerator = "rl_accel not installed"
    elif encoder["ascii85_encoder"] == "python":
        accelerator = f"rl_accel {version} installed but unused"
    else:
        accelerator = f"rl_accel {version}"
    setting = "ASCII85 on" if encoder["ascii85"] else "ASCII85 off"
    return f"{setting}, {ENCODER_NAMES[encoder['ascii85_encoder']]}, {accelerator}"


def join_words(words):
    """Joins words as a sentence lists them, as in "a, b and c"."""
    return " and ".join([", ".join(words[:-1]), words[-1]] if len(words) > 1 else words)


def check_encoders(before, after, paths):
    """Stops the script unless two results used the same known ASCII85 encoder."""
    results = list(
        zip(paths, (before["environment"], after["environment"]), strict=True)
    )
    missing = [path for path, each in results if "ascii85_encoder" not in each]
    if len(missing) == len(results):
        # both predate recording it, so they compare as they did
        return
    if missing:
        msg = (
            f"{missing[0]} was saved before results recorded how ReportLab "
            "encodes ASCII85, so measure its version again"
        )
        raise ScriptError(msg)
    # once, if a result is compared with itself
    unknown = dict.fromkeys(
        str(path) for path, each in results if each["ascii85_encoder"] == "unknown"
    )
    if unknown:
        msg = (
            f"{' and '.join(unknown)} encoded ASCII85 with neither ReportLab's "
            "Python encoder nor rl_accel's, so the comparison can't tell whether "
            "both versions encoded images the same way. Measure again without "
            "replacing ReportLab's encoder."
        )
        raise ScriptError(msg)
    old, new = ({key: each[key] for key in ENCODER_KEYS} for _, each in results)
    titles = {
        "ascii85": "ASCII85 setting",
        "ascii85_encoder": "ASCII85 encoder",
        "rl_accel": "rl_accel version",
    }
    different = [titles[key] for key in ENCODER_KEYS if old[key] != new[key]]
    if different:
        msg = (
            f"the results have a different {join_words(different)}, so they "
            f"can't be compared:\n* before: {describe_encoder(old)}\n"
            f"* after: {describe_encoder(new)}\n"
            "Measure both versions in the same environment."
        )
        raise ScriptError(msg)


def check_comparable(before, after, paths):
    """Stops the script if two results can't be compared."""
    for part in ("environment", "settings", "inputs", "tasks"):
        old, new = before[part], after[part]
        if part == "tasks":  # their names, since their results may differ
            old, new = dict.fromkeys(old, True), dict.fromkeys(new, True)
        different = sorted(
            key
            for key in old.keys() | new.keys()
            # the encoder is checked on its own, to say how to measure again
            if old.get(key) != new.get(key)
            and not (part == "environment" and key in ENCODER_KEYS)
        )
        if different:
            msg = (
                f"the results have different {part}, so they can't be compared: "
                f"{', '.join(different)}"
            )
            raise ScriptError(msg)
    check_encoders(before, after, paths)


def check_budgets(broken):
    """Prints the broken budgets, and stops the script if there are any."""
    if not broken:
        print("\nEvery budget is met.")
        return
    print("\nBroken budgets:\n")
    for task, condition, title, old, new, change, _ in broken:
        print(f"* {task}, {condition}, {title}: before {old}, after {new}, {change}")
    count = len(broken)
    msg = f"{count} {'budget is' if count == 1 else 'budgets are'} broken"
    raise ScriptError(msg)


def compare(args):
    """Prints what changed between two results, and checks the budgets."""
    paths = args.before, args.after
    before, after = (json.loads(path.read_text()) for path in paths)
    check_comparable(before, after, paths)
    print(f"Before: {format_source(before['source'])}")
    print(f"After: {format_source(after['source'])}")
    print(f"Environment: {format_environment(after['environment'])}")
    print("\nTime and memory show the median run, and the rest the highest run.\n")
    print("| Task | Cache | Metric | Before | After | Change | Budget |")
    print("| --- | --- | --- | ---: | ---: | --- | --- |")
    broken = []
    for name in before["tasks"]:
        for cells, is_over in compare_task(name, before, after):
            print(f"| {' | '.join(cells)} |")
            if is_over:
                broken.append(cells)

    missing = [name for name in TASKS if name not in before["tasks"]]
    if missing:
        print(f"\nNot compared: {', '.join(missing)}")
    settings = before["settings"]
    if settings["runs"] < DEFAULT_RUNS or settings["repeats"] < DEFAULT_REPEATS:
        print("\nThere are fewer runs than the default, so the result may be chance.")
    check_budgets(broken)


def at_least_two(value):
    """Parses a number of runs, which must be at least two."""
    number = int(value)
    if number < 2:
        msg = "must be at least 2"
        raise argparse.ArgumentTypeError(msg)
    return number


def main():
    parser = argparse.ArgumentParser(description="Benchmarks PyPDFForm workflows.")
    commands = parser.add_subparsers(dest="command", required=True)

    run_parser = commands.add_parser("run", help="measure the tasks")
    run_parser.add_argument(
        "--output", type=Path, default=ROOT / "temp" / "benchmark.json"
    )
    run_parser.add_argument(
        "--source", type=Path, default=ROOT, help="the checkout to measure"
    )
    run_parser.add_argument(
        "--runs", type=at_least_two, default=DEFAULT_RUNS, help="processes per task"
    )
    run_parser.add_argument(
        "--repeats",
        type=at_least_two,
        default=DEFAULT_REPEATS,
        help="runs of the worker task",
    )
    run_parser.add_argument(
        "--task", action="append", choices=list(TASKS), help="measure only this task"
    )

    compare_parser = commands.add_parser("compare", help="compare two results")
    compare_parser.add_argument("before", type=Path)
    compare_parser.add_argument("after", type=Path)

    measure_parser = commands.add_parser("measure")
    measure_parser.add_argument("name")
    measure_parser.add_argument("source", type=Path)
    measure_parser.add_argument("runs", type=int)

    args = parser.parse_args()
    try:
        if args.command == "run":
            run(args)
        elif args.command == "compare":
            compare(args)
        else:
            measure(args.name, args.source, args.runs)
    except ScriptError as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
