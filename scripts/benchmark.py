# -*- coding: utf-8 -*-
"""
Measures complete PyPDFForm workflows, and compares two sets of measurements.

`run` measures each task in new Python processes. In each process, the first
run is cold, since the caches of the library are empty, and the next one is
warm. The worker task repeats in one process instead. Each run opens its
inputs, does its work, and writes its output to a file. Importing PyPDFForm
isn't timed.

Each output is reopened and checked by this checkout, outside the measured
process. A failed check stops the benchmark with exit status 1, and the output
is kept.

`compare` shows what changed between two saved results. They must be from the
same machine, dependencies, inputs, and settings. Otherwise, it stops with exit
status 1.

Usage:
    python scripts/benchmark.py run [--output FILE] [--source DIR]
        [--runs N] [--repeats N] [--task NAME ...]
    python scripts/benchmark.py compare BEFORE AFTER
"""

import argparse
import hashlib
import json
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
SAMPLES = ROOT / "pdf_samples" / "input"
STYLED_FORM = SAMPLES / "scenario" / "issues" / "1087.pdf"
IMAGE_FORM = SAMPLES / "sample_template_with_image_field.pdf"
IMAGE = ROOT / "image_samples" / "sample_image.jpg"
FONT = ROOT / "font_samples" / "LiberationSerif-Regular.ttf"
PACKAGES = ("cryptography", "fonttools", "pikepdf", "pillow", "pypdf", "reportlab")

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

# metrics of a run, and whether they vary between runs of the same code
METRICS = {
    "seconds": ("Time", True),
    "peak_bytes": ("Peak memory", True),
    "resident_bytes": ("Memory in use", True),
    "output_bytes": ("Output size", False),
    "parses": ("Parses", False),
    "writes": ("Writes", False),
    "objects": ("Objects", False),
    "fonts": ("Fonts", False),
    "font_files": ("Font files", False),
    "images": ("Images", False),
    "forms": ("Form XObjects", False),
}
MEMORY = ("peak_bytes", "resident_bytes")
MACHINE_TABLE = ("seconds", "peak_bytes", "resident_bytes")
COUNT_TABLE = tuple(each for each in METRICS if each not in MACHINE_TABLE)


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


def extract_input(work_dir, pages):
    """Returns the path of the form that a page is extracted from."""
    return work_dir / "inputs" / f"extract_{pages}.pdf"


def merge_input(work_dir, index):
    """Returns the path of one of the merged forms."""
    return work_dir / "inputs" / f"merge_{index}.pdf"


def build_inputs(work_dir):
    """Writes the generated forms, and returns the checksum of every input."""
    (work_dir / "inputs").mkdir(parents=True)
    for pages in EXTRACT_PAGES:
        build_form(extract_input(work_dir, pages), "form", pages, extract_field_name)
    for index in range(max(MERGE_FORMS)):
        build_form(merge_input(work_dir, index), f"form {index}", 1, merge_field_name)

    paths = [STYLED_FORM, IMAGE_FORM, IMAGE, FONT]
    paths += sorted((work_dir / "inputs").iterdir())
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


def style_fill_write(_work_dir, output, turn):
    """Styles the text fields of a form, fills its fields, and writes it."""
    from PyPDFForm import PdfWrapper

    pdf = PdfWrapper(str(STYLED_FORM))
    pdf.register_font("custom", str(FONT))
    for widget in pdf.widgets.values():
        if type(widget).__name__ == "Text":
            widget.font = "custom"
            widget.font_size = FONT_SIZE
            widget.font_color = FONT_COLOR
    pdf.fill(get_fill_data(pdf.widgets, turn)).write(output)


def image_and_text(_work_dir, output, turn):
    """Fills an image field alongside text fields and checkboxes."""
    from PyPDFForm import PdfWrapper

    pdf = PdfWrapper(str(IMAGE_FORM))
    data = get_fill_data(pdf.widgets, turn)
    pdf.fill({**data, "image_1": str(IMAGE)}).write(output)


def extract(pages):
    """Returns the task that extracts the first page of a form."""

    def task(work_dir, output, _turn):
        from PyPDFForm import PdfWrapper

        PdfWrapper(str(extract_input(work_dir, pages))).pages[0].write(output)

    return task


def merge(count):
    """Returns the task that merges forms with colliding names and a custom font."""

    def task(work_dir, output, _turn):
        from PyPDFForm import PdfArray, PdfWrapper

        forms = PdfArray()
        for index in range(count):
            pdf = PdfWrapper(str(merge_input(work_dir, index)))
            pdf.register_font("custom", str(FONT))
            for widget in pdf.widgets.values():
                widget.font = "custom"
                widget.font_size = FONT_SIZE
                widget.font_color = FONT_COLOR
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


def measure(name, source, work_dir, output_dir, runs):
    """Runs a task several times in this process and prints each run as JSON."""
    import PyPDFForm
    import pypdf
    import reportlab.pdfgen.canvas

    package = Path(PyPDFForm.__file__).resolve().parent
    if package != source / "PyPDFForm":
        msg = f"measured {package} instead of {source / 'PyPDFForm'}"
        raise ScriptError(msg)

    calls = {"parses": 0, "writes": 0}
    # PdfWriter reads a stream with PdfReader, so that counts too
    count_calls(calls, pypdf.PdfReader, "__init__", "parses")
    count_calls(calls, pikepdf.Pdf, "open", "parses")
    count_calls(calls, pypdf.PdfWriter, "write", "writes")
    count_calls(calls, pikepdf.Pdf, "save", "writes")
    count_calls(calls, reportlab.pdfgen.canvas.Canvas, "save", "writes")

    task = TASKS[name]["task"]
    for turn in range(runs):
        output = output_dir / f"{turn}.pdf"
        # the cold and warm runs of a task use the same data, and the worker
        # new data each time
        turn_data = turn if TASKS[name].get("worker") else 0
        calls.update(parses=0, writes=0)
        start = time.perf_counter()
        details = task(work_dir, str(output), turn_data)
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


def get_drawn_images(stream):
    """Returns the page number, pixels, and placement of each image that is drawn."""
    images = []

    def walk(number, content, resources, matrix):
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
                if each.get("/Subtype") == Name.Image:
                    pixels = get_pixels(pikepdf.PdfImage(each).as_pil_image())
                    # the matrix that maps the unit square to the page
                    placement = tuple(round(v, 2) for v in matrix.shorthand)
                    images.append((number, pixels, placement))
                else:
                    values = [float(v) for v in each.get("/Matrix", [1, 0, 0, 1, 0, 0])]
                    inner = each.get("/Resources", resources)
                    walk(number, each, inner, pikepdf.Matrix(*values) @ matrix)

    with pikepdf.Pdf.open(BytesIO(stream)) as pdf:
        for number, page in enumerate(pdf.pages, 1):
            resources = page.obj.get("/Resources", Dictionary())
            walk(number, page, resources, pikepdf.Matrix())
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
                if annot.get("/Subtype") != Name.Widget:
                    continue
                parts = []
                field = annot
                while field is not None:
                    if "/T" in field:
                        parts.append(str(field.T))
                    field = field.get("/Parent")
                widgets.append(
                    (
                        number,
                        ".".join(reversed(parts)),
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


def check_styled(_work_dir, stream, turn, _details):
    """Checks a styled and filled form."""
    from PyPDFForm import PdfWrapper

    before = STYLED_FORM.read_bytes()
    template = PdfWrapper(before)
    reopened = check_filled(before, stream, get_fill_data(template.widgets, turn))
    assert list(reopened.widgets) == list(template.widgets)
    assert get_drawn_images(stream) == get_drawn_images(before)
    widgets = reopened.widgets.values()
    check_style(stream, [w for w in widgets if type(w).__name__ == "Text"])


def check_image(_work_dir, stream, turn, _details):
    """Checks a form with a filled image and text fields."""
    from PIL import Image
    from PyPDFForm import PdfWrapper

    before = IMAGE_FORM.read_bytes()
    data = get_fill_data(PdfWrapper(before).widgets, turn)
    # the image is drawn on the page in place of its field
    check_filled(before, stream, data, {"image_1"})
    ((page, *_, field_box),) = [e for e in get_widgets(before) if e[1] == "image_1"]
    drawn = get_drawn_images(stream)
    for each in get_drawn_images(before):
        drawn.remove(each)
    ((number, pixels, placement),) = drawn
    assert number == page
    # stretched to the field's bounds, and neither turned nor mirrored
    left, bottom, right, top = field_box
    expected = (right - left, 0, 0, top - bottom, left, bottom)
    assert all(
        abs(actual - each) <= PLACEMENT_TOLERANCE
        for actual, each in zip(placement, expected, strict=True)
    ), (placement, expected)
    # clips, other content, and layers can hide an image that is drawn
    with Image.open(IMAGE) as image:
        assert pixels == get_pixels(image)
        difference = get_visible_difference(stream, page, field_box, image)
    assert difference <= MAX_DIFFERENCE, difference


def check_extracted(pages):
    """Returns the check of a page extracted from a form."""

    def check(work_dir, stream, _turn, _details):
        from PyPDFForm import PdfWrapper

        from tests.support import checks

        before = extract_input(work_dir, pages).read_bytes()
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

    def check(work_dir, stream, _turn, names):
        from PyPDFForm import PdfWrapper

        data = {}
        widgets = []
        texts = []
        for index in range(count):
            before = merge_input(work_dir, index).read_bytes()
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
                subtype = obj.get("/Subtype")
                counts["images"] += subtype == Name.Image
                counts["forms"] += subtype == Name.Form
            elif isinstance(obj, Dictionary):
                counts["fonts"] += obj.get("/Type") == Name.Font
                for key in ("/FontFile", "/FontFile2", "/FontFile3"):
                    if key in obj:
                        font_files.add(obj[key].objgen)
    counts["font_files"] = len(font_files)
    return {"output_bytes": len(stream), **counts}


TASKS = {
    "style_fill_write": {"task": style_fill_write, "check": check_styled},
    "image_and_text": {"task": image_and_text, "check": check_image},
    **{
        f"extract_{pages}": {"task": extract(pages), "check": check_extracted(pages)}
        for pages in EXTRACT_PAGES
    },
    **{
        f"merge_{count}": {"task": merge(count), "check": check_merged(count)}
        for count in MERGE_FORMS
    },
    "worker": {"task": style_fill_write, "check": check_styled, "worker": True},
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
        root = Path("/sys/fs/cgroup")
        if controllers:
            if "cpu" not in controllers.split(","):
                continue
            # version 1 has a directory for the controllers
            root = root / controllers if (root / controllers).is_dir() else root / "cpu"
        # a parent's limit applies too, and a container may not show the path
        directory = root / path.lstrip("/")
        for each in (directory, *directory.parents):
            if not each.is_relative_to(root):
                break
            try:
                if controllers:
                    quota = (each / "cpu.cfs_quota_us").read_text().strip()
                    period = (each / "cpu.cfs_period_us").read_text().strip()
                else:
                    quota, period = (each / "cpu.max").read_text().split()
            except OSError:
                continue
            if quota not in ("max", "-1"):
                limits.append(int(quota) / int(period))
    return min(limits, default=None)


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


def run_process(name, source, work_dir, runs):
    """Measures runs of a task in a new process, then checks each output."""
    output_dir = work_dir / "outputs" / name
    shutil.rmtree(output_dir, ignore_errors=True)
    output_dir.mkdir(parents=True)
    result = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).resolve()),
            "measure",
            name,
            str(source),
            str(work_dir),
            str(output_dir),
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

    samples = []
    checked = {}
    for line in result.stdout.splitlines():
        each = json.loads(line)
        output = output_dir / f"{len(samples)}.pdf"
        stream = output.read_bytes()
        # everything the check is given, so nothing unchecked is reused
        details = json.dumps(each["details"], sort_keys=True)
        key = hashlib.sha256(stream).hexdigest(), each["turn"], details
        if key not in checked:
            try:
                TASKS[name]["check"](work_dir, stream, each["turn"], each["details"])
            except Exception as error:
                msg = f"{name} run {len(samples) + 1} failed its check: {error!r}\nThe output is {output}."
                raise ScriptError(msg) from error
            checked[key] = describe_output(stream)
        samples.append({**each["run"], **checked[key]})
        output.unlink()
    return samples


def run(args):
    """Measures the tasks and saves the results."""
    if not __debug__:
        # the checks of the outputs are assertions
        msg = "the checks need Python's assertions, so unset PYTHONOPTIMIZE and run Python without -O or -OO"
        raise ScriptError(msg)
    source = args.source.resolve()
    output = args.output.resolve()
    names = args.task or list(TASKS)
    if output.is_relative_to(WORK_DIR):
        msg = f"{WORK_DIR} is emptied by each run, so save the results elsewhere"
        raise ScriptError(msg)
    if "image_and_text" in names and shutil.which("pdftoppm") is None:
        msg = "image_and_text needs pdftoppm, which is part of Poppler"
        raise ScriptError(msg)
    shutil.rmtree(WORK_DIR, ignore_errors=True)
    results = {
        "environment": get_environment(),
        "source": get_source(source),
        "settings": {"runs": args.runs, "repeats": args.repeats},
        "inputs": build_inputs(WORK_DIR),
        "tasks": {},
    }
    for name in names:
        print(f"Measuring {name}", flush=True)
        processes = (
            [run_process(name, source, WORK_DIR, args.repeats)]
            if TASKS[name].get("worker")
            else [run_process(name, source, WORK_DIR, 2) for _ in range(args.runs)]
        )
        results["tasks"][name] = {
            "cold": [samples[0] for samples in processes],
            "warm": [each for samples in processes for each in samples[1:]],
        }
    shutil.rmtree(WORK_DIR)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(results, indent=2) + "\n")
    print(format_results(results))
    print(f"\nResults: {output}")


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


def format_samples(samples, metric):
    """Formats the median and range of a metric."""
    values = get_values(samples, metric)
    if not values:
        return "n/a"
    median = format_value(metric, statistics.median(values))
    low, high = (format_value(metric, each) for each in (min(values), max(values)))
    return median if low == high else f"{median} ({low} to {high})"


def get_worker_memory(results, metric):
    """
    Returns the memory of the worker after its last run, and its growth since
    run 2, or None if it wasn't measured.

    The runs follow each other in one process, so their range hides a trend.
    Run 2 is the first one with warm caches.
    """
    for name, conditions in results["tasks"].items():
        if TASKS[name].get("worker"):
            values = get_values(conditions["warm"], metric)
            if values:
                return values[-1], values[-1] - values[0]
    return None


def format_worker_memory(results):
    """Formats the memory of the worker across its runs as a Markdown table."""
    lines = []
    for metric in MEMORY:
        memory = get_worker_memory(results, metric)
        if memory:
            last, growth = (format_value(metric, each) for each in memory)
            lines.append(f"| {METRICS[metric][0]} | {last} | {growth} |")
    if lines:
        lines[:0] = [
            "",
            "| `worker` | Last run | Growth since run 2 |",
            "| --- | ---: | ---: |",
        ]
    return lines


def format_results(results):
    """Formats results as Markdown tables."""
    lines = []
    for metrics in (MACHINE_TABLE, COUNT_TABLE):
        titles = ["Task", "Cache", "Runs", *(METRICS[each][0] for each in metrics)]
        lines += ["", f"| {' | '.join(titles)} |"]
        lines.append(f"| --- | --- |{' ---: |' * (len(metrics) + 1)}")
        for name, conditions in results["tasks"].items():
            for condition, samples in conditions.items():
                cells = [format_samples(samples, each) for each in metrics]
                cells = [f"`{name}`", condition, str(len(samples)), *cells]
                lines.append(f"| {' | '.join(cells)} |")
    return "\n".join(lines + format_worker_memory(results))


def describe_change(metric, before, after, one_process):
    """Describes how a metric changed, or returns None if it didn't."""
    old, new = statistics.median(before), statistics.median(after)
    varies = METRICS[metric][1]
    if not varies and sorted(before) == sorted(after):
        return None
    change = f" ({(new - old) / old:+.1%})" if old else ""
    # the runs of one process aren't independent, so they don't show variation
    overlap = max(before) >= min(after) and max(after) >= min(before)
    if varies and not one_process and overlap:
        return f"within variation{change}"
    if old == new:
        result = "same median"
    else:
        result = f"{'higher' if new > old else 'lower'}{change}"
    return f"{result}, one process" if varies and one_process else result


def compare_worker_memory(before, after):
    """Yields the rows that compare the memory of the worker across its runs."""
    for metric in MEMORY:
        old_memory = get_worker_memory(before, metric)
        new_memory = get_worker_memory(after, metric)
        if old_memory is None or new_memory is None:
            continue
        for index, title in enumerate(("last run", "growth since run 2")):
            old, new = old_memory[index], new_memory[index]
            if old == new:
                change = "same"
            else:
                amount = format_value(metric, abs(new - old))
                sign = "+" if new > old else "-"
                percent = f", {(new - old) / old:+.1%}" if index == 0 else ""
                change = f"{'higher' if new > old else 'lower'} ({sign}{amount}{percent}), one process"
            yield [
                "`worker`",
                "warm",
                f"{METRICS[metric][0]}, {title}",
                format_value(metric, old),
                format_value(metric, new),
                change,
            ]


def compare_task(name, before, after):
    """Yields the rows that compare a task."""
    worker = TASKS[name].get("worker", False)
    for condition, old in before["tasks"][name].items():
        new = after["tasks"].get(name, {}).get(condition, [])
        for metric, (title, _) in METRICS.items():
            if worker and condition == "warm" and metric in MEMORY:
                continue  # compared across the runs instead
            values = get_values(old, metric), get_values(new, metric)
            change = describe_change(metric, *values, worker) if all(values) else None
            if change:
                cells = [format_samples(each, metric) for each in (old, new)]
                yield [f"`{name}`", condition, title, *cells, change]
    if worker and name in after["tasks"]:
        yield from compare_worker_memory(before, after)


def compare(args):
    """Prints what changed between two results."""
    before, after = (json.loads(path.read_text()) for path in (args.before, args.after))
    for part in ("environment", "settings", "inputs"):
        different = sorted(
            key
            for key in before[part].keys() | after[part].keys()
            if before[part].get(key) != after[part].get(key)
        )
        if different:
            msg = f"the results have different {part}, so they can't be compared: {', '.join(different)}"
            raise ScriptError(msg)

    print("| Task | Cache | Metric | Before | After | Change |")
    print("| --- | --- | --- | ---: | ---: | --- |")
    for name in before["tasks"]:
        for cells in compare_task(name, before, after):
            print(f"| {' | '.join(cells)} |")
    missing = sorted(before["tasks"].keys() ^ after["tasks"].keys())
    if missing:
        print(f"\nOnly in one of the results: {', '.join(missing)}")


def positive(value):
    """Parses a number of runs."""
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
        "--runs", type=positive, default=5, help="processes per task"
    )
    run_parser.add_argument(
        "--repeats", type=positive, default=50, help="runs of the worker task"
    )
    run_parser.add_argument(
        "--task", action="append", choices=list(TASKS), help="measure only this task"
    )

    compare_parser = commands.add_parser("compare", help="compare two results")
    compare_parser.add_argument("before", type=Path)
    compare_parser.add_argument("after", type=Path)

    measure_parser = commands.add_parser("measure")
    measure_parser.add_argument("name")
    for each in ("source", "work_dir", "output_dir"):
        measure_parser.add_argument(each, type=Path)
    measure_parser.add_argument("runs", type=int)

    args = parser.parse_args()
    try:
        if args.command == "run":
            run(args)
        elif args.command == "compare":
            compare(args)
        else:
            measure(args.name, args.source, args.work_dir, args.output_dir, args.runs)
    except ScriptError as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
