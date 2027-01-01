"""Sign the signature samples, check each signature and render the results.

scripts/viewers.py runs `signature_fields` after the image fields. Each
signer has a disposable RSA-2048 digital ID, made in memory and saved only in
a temporary directory for the CLI to read, with a random password that is
never printed. The signed PDFs come from the Python and CLI examples in
docs/fill.md. scripts/signature_checks.py checks each one, also after
writing, clearing the caches and reopening it, and checks that a changed
byte fails. The sheets show each signature next to the blank template and
Acrobat's save, and the handwritten image drawn with `draw_on_page`. See
docs/dev_test.md.
"""

import secrets
import tempfile
from io import BytesIO
from pathlib import Path
from typing import NamedTuple

import pikepdf

from PyPDFForm import Fields, InvalidInputError, InvalidOperationError, PdfWrapper
from scripts.signature_checks import (
    FIELD,
    Signed,
    Signer,
    check_changed,
    check_copies,
    check_signed,
    expect_cli_error,
    expect_error,
    find_widget,
    quiet_pyhanko,
    read_signature,
    run_cli,
    run_update,
    unsigned,
)
from scripts.viewer_batch_signatures import (
    batch_signatures,
    check_batch,
    check_batch_changes,
)
from scripts.viewers import (
    IMAGE_PATHS,
    MODES,
    ImageCase,
    changed_outside,
    check_image,
    compare_images,
    mean_difference,
    pixels,
    save_sheet,
    touched,
)
from tests.support.builders import (
    get_certificate_fingerprint,
    make_digital_id,
    make_signer,
    with_signature_field,
)
from tests.support.checks import describe_cms
from tests.support.corpus import ROOT, SAMPLES

SIGNATURE_TEMPLATE = Path(SAMPLES, "signature/sample_template_with_signature.pdf")
OVERLAP_TEMPLATE = Path(SAMPLES, "signature/sample_template_with_signature_overlap.pdf")
# Acrobat's save of SIGNATURE_TEMPLATE after signing it with a self-signed
# RSA-2048 ID (#2388)
ACROBAT_SIGNED = Path(SAMPLES, "scenario/issues/PPF-2388.pdf")
# page 5 has two empty signature fields and text fields without appearances
FULL_KEY = Path(SAMPLES, "sample_template_with_full_key.pdf")
FULL_KEY_FIELD = "Signature17"
FULL_KEY_VALUES = {"Nom Prénom P5": "Jane Roe", "Fait à": "Paris"}
# the only sample whose form sets /NeedAppearances
VIEWER_DRAWN = Path(SAMPLES, "scenario/issues/PPF-1162.pdf")
# how the error for a form that asks viewers to draw its fields names the entry
NEED_APPEARANCES = "(/NeedAppearances)"
PREFILLED = Path(SAMPLES, "sample_template_filled.pdf")
TEXT_TEMPLATE = Path(SAMPLES, "sample_template.pdf")
HANDWRITING = Path(ROOT, "image_samples/sample_signature.png")
SIGNER = "Jane Roe"
# who signs Signature17 of FULL_KEY when SIGNER signs Signature19
SECOND_SIGNER = "John Doe"
# the longest common name that RFC 5280 allows, 64 characters
LONG_NAME = "Alexandra Montgomery-Fitzwilliam, Office of Very Long Names Ltd."
# a name that Helvetica's WinAnsiEncoding can show, and one it can't, for
# which the appearance shows "Digitally signed" alone
ACCENTED_NAME = "Zoë Ångström-Müller"
UNSHOWN_NAME = "张伟"
# a signature field that fill() can sign, created to the right of the
# template's field, too narrow for LONG_NAME at the smallest font size
NARROW = Fields.SignatureField("narrow", 1, 340, 700, width=120, height=30)
# how far around the fields the crops of the sheets reach, in points
MARGIN = 8


def make_signers(folder):
    """Save a disposable ID for each name, each with its own random password.

    The ID of SIGNER is also saved without a password, as "no password".
    """
    signers = {}
    for name in (SIGNER, SECOND_SIGNER, LONG_NAME, ACCENTED_NAME, UNSHOWN_NAME):
        key, certificate = make_signer(name)
        password = secrets.token_urlsafe(16)
        path = Path(folder, f"{len(signers)}.p12")
        path.write_bytes(make_digital_id(key, certificate, password=password.encode()))
        fingerprint = get_certificate_fingerprint(certificate)
        signers[name] = Signer(name, path, fingerprint, password)
    key, certificate = make_signer(SIGNER)
    path = Path(folder, "no-password.p12")
    path.write_bytes(make_digital_id(key, certificate))
    signers["no password"] = Signer(
        SIGNER, path, get_certificate_fingerprint(certificate)
    )
    return signers


class Sheet(NamedTuple):
    """PDFs to render side by side, the first unsigned, on one page."""

    name: str
    columns: dict[str, bytes]
    page: int = 1
    # the fields to show, the signature field first
    fields: tuple[str, ...] = (FIELD,)


def compare_sheet(directory, report, sheet):
    """Render each column in each path and compare it with the first column.

    Report the average difference inside the signature field and the paths
    that changed any pixel outside the fields.
    """
    reference = next(iter(sheet.columns.values()))
    with pikepdf.open(BytesIO(reference)) as pdf:
        page = pdf.pages[sheet.page - 1]
        top = float(page.mediabox[3])
        rectangles = [
            tuple(float(each) for each in find_widget(pdf, name)[1].Rect)
            for name in sheet.fields
        ]
    left, bottom = (min(box[index] for box in rectangles) for index in (0, 1))
    right, upper = (max(box[index] for box in rectangles) for index in (2, 3))
    crop = pixels(top, (left - MARGIN, bottom - MARGIN, right + MARGIN, upper + MARGIN))
    inside = [pixels(top, rectangles[0])]
    fields = [touched(top, box) for box in rectangles]

    baseline = {
        label: render(reference, sheet.page) for label, render in IMAGE_PATHS.items()
    }
    crops, differences, changed = {}, {}, []
    for column, stream in sheet.columns.items():
        crops[column], differences[column] = {}, {}
        for label, render in IMAGE_PATHS.items():
            image = render(stream, sheet.page)
            crops[column][label] = image.crop(crop)
            differences[column][label] = mean_difference(image, baseline[label], inside)
            if changed_outside(baseline[label], image, fields):
                changed.append(f"{label} ({column})")
    save_sheet(directory / f"{sheet.name}.png", crops)

    width = max(11, *(len(each) + 2 for each in sheet.columns))
    print(sheet.name, file=report)
    print(
        f"    {'':16}" + "".join(f"{each:>{width}}" for each in sheet.columns),
        file=report,
    )
    for label in IMAGE_PATHS:
        values = "".join(
            f"{differences[column][label]:{width}.1f}" for column in sheet.columns
        )
        print(f"    {label:16}{values}", file=report)
    print(
        f"    Changed outside the fields: {', '.join(changed) or 'nothing'}",
        file=report,
    )


def blank_template_signatures(signers, folder):
    """Sign the blank signature template with the Python and CLI examples.

    Return the signed PDFs and the wrappers of the Python ones.
    """
    template = SIGNATURE_TEMPLATE
    jane = signers[SIGNER]
    default = unsigned(template)
    acrobat = ACROBAT_SIGNED.read_bytes()
    der = read_signature(acrobat, FIELD).der
    (acrobat_signer,) = describe_cms(der)["certificates"]
    # Acrobat's own appearance, and no CMS signing time
    signed = {
        "acrobat": Signed(
            "acrobat",
            acrobat,
            template.read_bytes(),
            acrobat_signer,
            None,
            signing_time=False,
        )
    }
    wrappers = {}
    for label, signer, options in [
        ("python", jane, {}),
        ("python-no-password", signers["no password"], {}),
        ("generated", jane, {"generate_appearance_streams": True}),
        ("long", signers[LONG_NAME], {}),
        ("accented", signers[ACCENTED_NAME], {}),
        ("unshown", signers[UNSHOWN_NAME], {}),
    ]:
        # the Python example of docs/fill.md
        pdf = PdfWrapper(str(template), **options).fill(
            {FIELD: signer.identity()}, readonly=False
        )
        wrappers[label] = pdf
        signed[label] = Signed(
            label,
            pdf.read(),
            unsigned(template, **options),
            signer.fingerprint,
            signer.name,
        )

    status, printed, output = run_cli(
        folder, template, {FIELD: str(jane.path)}, {FIELD: jane.password}
    )
    assert status == 0, f"the CLI failed: {printed}"
    signed["cli"] = Signed("cli", output, default, jane.fingerprint, SIGNER)
    return signed, wrappers


def overlap_signatures(signers):
    """Sign the template whose field overlaps the page's drawing."""
    signed = {}
    for label, signer in [("overlap", SIGNER), ("overlap-long", LONG_NAME)]:
        signer = signers[signer]
        pdf = PdfWrapper(str(OVERLAP_TEMPLATE)).fill({FIELD: signer.identity()})
        signed[label] = Signed(
            label,
            pdf.read(),
            unsigned(OVERLAP_TEMPLATE),
            signer.fingerprint,
            signer.name,
        )
    return signed


def narrow_signatures(signers):
    """Sign a created field too narrow for a long name at the smallest size.

    Return the form with the field, unsigned, and the signed PDFs.
    """
    created = PdfWrapper(str(SIGNATURE_TEMPLATE)).bulk_create_fields([NARROW]).read()
    signed = {}
    for label, signer in [("narrow", SIGNER), ("narrow-long", LONG_NAME)]:
        signer = signers[signer]
        pdf = PdfWrapper(created).fill({NARROW.name: signer.identity()})
        signed[label] = Signed(
            label,
            pdf.read(),
            PdfWrapper(created).read(),
            signer.fingerprint,
            signer.name,
            field=NARROW.name,
        )
    return created, signed


def full_key_signatures(signers, folder, report):
    """Sign Signature17 on page 5 alone, after filling, and after reopening."""
    jane = signers[SIGNER]
    key, generated = FULL_KEY_FIELD, {"generate_appearance_streams": True}
    values = {**FULL_KEY_VALUES, key: jane.identity()}
    filled = unsigned(FULL_KEY, FULL_KEY_VALUES, **generated)

    def signed(label, stream, template):
        return Signed(label, stream, template, jane.fingerprint, SIGNER, 5, key)

    # a signature alone in the default mode, though some empty text fields
    # have no appearance, and the Fill and Sign examples
    alone = PdfWrapper(str(FULL_KEY)).fill({key: jane.identity()}).read()
    together = PdfWrapper(str(FULL_KEY), **generated).fill(values).read()
    status, printed, cli = run_cli(
        folder,
        FULL_KEY,
        {**FULL_KEY_VALUES, key: str(jane.path)},
        {key: jane.password},
        "--generate-appearance-streams",
    )
    assert status == 0, f"the CLI failed: {printed}"
    results = {
        "signature-only": signed("signature-only", alone, unsigned(FULL_KEY)),
        "fill-and-sign": signed("fill-and-sign", together, filled),
        "cli-fill-and-sign": signed("cli-fill-and-sign", cli, filled),
    }

    # reopened after a generated fill, which has the appearances, by default
    reopened = PdfWrapper(filled).fill({key: jane.identity()}).read()
    results["reopened"] = signed("reopened", reopened, PdfWrapper(filled).read())
    # reopened after a default fill, which removed them: by default it can't
    # be signed, and generating them signs it
    plain = unsigned(FULL_KEY, FULL_KEY_VALUES)
    pdf = PdfWrapper(plain)
    lines = expect_error(
        "reopened default fill, by default",
        InvalidOperationError,
        ["'Fait à' on page 5, 'Nom Prénom P5' on page 5 have a value but no"],
        lambda: pdf.fill({key: jane.identity()}),
    )
    assert pdf.read() == PdfWrapper(plain).read(), "the failed fill changed the PDF"
    # the same with the CLI: a default fill, then signing it by default
    status, printed, cli_plain = run_cli(folder, FULL_KEY, FULL_KEY_VALUES, {})
    assert status == 0, f"the CLI failed: {printed}"
    plain_path = Path(folder, "default-fill.pdf")
    plain_path.write_bytes(cli_plain)
    lines += expect_cli_error(
        "CLI on a reopened default fill, by default",
        run_cli(folder, plain_path, {key: str(jane.path)}, {key: jane.password}),
        [
            "'Fait à' on page 5, 'Nom Prénom P5' on page 5 have a value but no",
            "--generate-appearance-streams",
        ],
    )
    regenerated = PdfWrapper(plain, **generated).fill({key: jane.identity()}).read()
    results["reopened-generated"] = signed(
        "reopened-generated", regenerated, PdfWrapper(plain, **generated).read()
    )
    print("\n".join(lines), file=report)
    return results


def appearance_signatures(signers, folder, report):
    """Sign a prefilled form and PPF-1162, and expect the documented errors."""
    jane = signers[SIGNER]
    identity = jane.identity
    generated = {"generate_appearance_streams": True}
    results, lines = {}, []

    # a prefilled form with appearances signs by default
    prefilled = with_signature_field(PREFILLED.read_bytes())
    stream = PdfWrapper(prefilled).fill({FIELD: identity()}).read()
    results["prefilled"] = Signed(
        "prefilled", stream, PdfWrapper(prefilled).read(), jane.fingerprint, SIGNER
    )

    # PPF-1162 sets /NeedAppearances, which the default mode keeps
    source = with_signature_field(VIEWER_DRAWN.read_bytes())
    path = Path(folder, "ppf-1162.pdf")
    path.write_bytes(source)
    pdf = PdfWrapper(source)
    lines += expect_error(
        "PPF-1162 by default",
        InvalidOperationError,
        [NEED_APPEARANCES, "generate_appearance_streams=True"],
        lambda: pdf.fill({FIELD: identity()}),
    )
    with pikepdf.open(BytesIO(pdf.read())) as kept:
        assert kept.Root.AcroForm.NeedAppearances is True, "lost /NeedAppearances"
    lines += expect_cli_error(
        "CLI on PPF-1162 by default",
        run_cli(folder, path, {FIELD: str(jane.path)}, {FIELD: jane.password}),
        [NEED_APPEARANCES, "--generate-appearance-streams"],
    )
    template = PdfWrapper(source, **generated).read()
    with pikepdf.open(BytesIO(template)) as cleared:
        assert "/NeedAppearances" not in cleared.Root.AcroForm, "kept the flag"
    # the page comes from a longer form, whose other widgets the catalog
    # still lists, so assert_signature_widget can't check it, as in #2392's
    # tests
    stream = PdfWrapper(source, **generated).fill({FIELD: identity()}).read()
    results["ppf-1162"] = Signed(
        "ppf-1162", stream, template, jane.fingerprint, SIGNER, structure=False
    )
    status, printed, output = run_cli(
        folder,
        path,
        {FIELD: str(jane.path)},
        {FIELD: jane.password},
        "--generate-appearance-streams",
    )
    assert status == 0, f"the CLI failed on PPF-1162: {printed}"
    results["cli-ppf-1162"] = Signed(
        "cli-ppf-1162", output, template, jane.fingerprint, SIGNER, structure=False
    )

    # need_appearances=True can't sign, and the generator can't draw
    # centered text, so that can't sign either
    lines += expect_error(
        "need_appearances=True",
        InvalidOperationError,
        [NEED_APPEARANCES, "generate_appearance_streams=True"],
        lambda: PdfWrapper(str(SIGNATURE_TEMPLATE), need_appearances=True).fill(
            {FIELD: identity()}
        ),
    )
    lines += expect_cli_error(
        "CLI with --need-appearances",
        run_cli(
            folder,
            SIGNATURE_TEMPLATE,
            {FIELD: str(jane.path)},
            {FIELD: jane.password},
            "--need-appearances",
        ),
        [NEED_APPEARANCES, "--generate-appearance-streams"],
    )
    centered = PdfWrapper(with_signature_field(TEXT_TEMPLATE.read_bytes()), **generated)
    centered.widgets["test"].alignment = 1
    lines += expect_error(
        "centered text, generated",
        InvalidOperationError,
        ["'test' on page 1 has a value but no appearance stream", "can't generate"],
        lambda: centered.fill({"test": "hello", FIELD: identity()}),
    )
    # the same with the CLI, which centers the field with `update field`
    centered_path = Path(folder, "centered.pdf")
    centered_path.write_bytes(with_signature_field(TEXT_TEMPLATE.read_bytes()))
    run_update(folder, centered_path, {"test": {"alignment": 1}})
    assert PdfWrapper(str(centered_path)).widgets["test"].alignment == 1
    lines += expect_cli_error(
        "CLI on centered text, generated",
        run_cli(
            folder,
            centered_path,
            {"test": "hello", FIELD: str(jane.path)},
            {FIELD: jane.password},
            "--generate-appearance-streams",
        ),
        ["'test' on page 1 has a value but no appearance stream", "can't generate"],
    )
    # an image without draw_on_page is read as a digital ID
    image = "Cannot parse the digital ID for signature field 'signature' as PKCS#12"
    lines += expect_error(
        "image as a digital ID",
        InvalidInputError,
        [image, "enable `draw_on_page`"],
        lambda: PdfWrapper(str(SIGNATURE_TEMPLATE)).fill({FIELD: str(HANDWRITING)}),
    )
    lines += expect_cli_error(
        "CLI with an image as a digital ID",
        run_cli(folder, SIGNATURE_TEMPLATE, {FIELD: str(HANDWRITING)}, {FIELD: None}),
        [image, "enable `draw_on_page`"],
    )
    print("\n".join(lines), file=report)
    return results


def drawn_cases():
    """Yield the drawings of the handwritten image, by name and mode."""
    for prefix, template in [
        ("drawn", SIGNATURE_TEMPLATE),
        ("overlap-drawn", OVERLAP_TEMPLATE),
    ]:
        stream = template.read_bytes()
        for suffix, ratio in [("", True), ("-stretch", False)]:
            cases = {}
            for mode, options in MODES.items():
                pdf = PdfWrapper(stream, **options)
                pdf.widgets[FIELD].draw_on_page = True
                pdf.widgets[FIELD].preserve_aspect_ratio = ratio
                after = pdf.fill({FIELD: str(HANDWRITING)}).read()
                before = PdfWrapper(stream, **options).read()
                case = ImageCase(
                    prefix + suffix,
                    stream,
                    before,
                    after,
                    HANDWRITING,
                    names=(FIELD,),
                    draw=True,
                    ratio=ratio,
                )
                check_image(case, options)
                cases[mode] = case
            yield prefix + suffix, cases


def signature_fields(directory, openssl):
    """Sign, check and render the signature samples in directory/signatures."""
    directory = directory / "signatures"
    directory.mkdir()
    report_path = directory / "signatures.txt"
    with (
        tempfile.TemporaryDirectory() as folder,
        report_path.open("w", encoding="utf-8") as report,
    ):
        print("Signing the signature samples", flush=True)
        quiet_pyhanko()
        signers = make_signers(folder)
        blank, wrappers = blank_template_signatures(signers, folder)
        overlap = overlap_signatures(signers)
        created, narrow = narrow_signatures(signers)
        print("Errors that signing gives", file=report)
        full_key = full_key_signatures(signers, folder, report)
        others = appearance_signatures(signers, folder, report)
        batches = batch_signatures(
            FULL_KEY, (signers[SECOND_SIGNER], signers[SIGNER]), folder
        )
        print(file=report)

        print("Checking the signatures", flush=True)
        print(
            "Signatures checked with the tests' checks (pyHanko, without trust "
            "roots), pdfsig -nocert and OpenSSL cms -verify -noverify",
            file=report,
        )
        for signed in [
            *blank.values(),
            *overlap.values(),
            *narrow.values(),
            *full_key.values(),
            *others.values(),
        ]:
            print("\n".join(check_signed(signed, directory, openssl)), file=report)
        # the CLI's output, reopened in Python
        wrappers["cli"] = PdfWrapper(blank["cli"].stream)
        for label in ("python", "cli"):
            print(f"{label} copies:", file=report)
            lines = check_copies(wrappers[label], blank[label], directory, openssl)
            print("\n".join(lines), file=report)
        for label in ("python", "cli"):
            lines = check_changed(blank[label], directory, openssl)
            print("\n".join(lines), file=report)
        print(file=report)

        print(
            "Both fields of page 5 of sample_template_with_full_key.pdf signed in "
            "one fill, each signature checked with the tests' checks, pdfsig "
            "-nocert, OpenSSL cms -verify -noverify and pyHanko, without trust "
            "roots",
            file=report,
        )
        for batch in batches:
            print("\n".join(check_batch(batch, directory, openssl)), file=report)
        lines = check_batch_changes(batches[0], directory, openssl)
        print("\n".join(lines), file=report)
        print(file=report)

        print("Rendering the signatures", flush=True)
        print(
            "Average difference from the first column inside the signature "
            "field, from 0 to 255. Signed fields should show in the screen and "
            "print rows and disappear in the hidden rows, where 0 means that "
            "the field looks as in the first column.",
            file=report,
        )
        sheets = [
            Sheet(
                "signed",
                {
                    "blank": SIGNATURE_TEMPLATE.read_bytes(),
                    **{
                        label: blank[label].stream
                        for label in ("acrobat", "python", "cli", "generated")
                    },
                },
            ),
            Sheet(
                "names",
                {
                    "blank": SIGNATURE_TEMPLATE.read_bytes(),
                    **{
                        label: blank[label].stream
                        for label in ("python", "long", "accented", "unshown")
                    },
                },
            ),
            Sheet(
                "overlap",
                {
                    "blank": OVERLAP_TEMPLATE.read_bytes(),
                    **{label: each.stream for label, each in overlap.items()},
                },
            ),
            Sheet(
                "narrow",
                {
                    "unsigned": created,
                    **{label: each.stream for label, each in narrow.items()},
                },
                fields=(NARROW.name,),
            ),
            Sheet(
                "full-key",
                {
                    "blank": FULL_KEY.read_bytes(),
                    **{label: each.stream for label, each in full_key.items()},
                },
                5,
                (FULL_KEY_FIELD, *FULL_KEY_VALUES),
            ),
            Sheet(
                "batch",
                {
                    "blank": FULL_KEY.read_bytes(),
                    **{each.label: each.stream for each in batches},
                },
                5,
                ("Signature17", "Signature19"),
            ),
            # compared with the form opened with generated appearances, which
            # draws its text fields as the signed ones do
            Sheet(
                "ppf-1162",
                {
                    "unsigned": others["ppf-1162"].template,
                    "python": others["ppf-1162"].stream,
                    "cli": others["cli-ppf-1162"].stream,
                },
            ),
        ]
        for sheet in sheets:
            print("Rendering", sheet.name, flush=True)
            compare_sheet(directory, report, sheet)

        print(
            "\nDrawn images: the average difference from the expected picture, "
            "from 0 to 255, in each mode. The drawing is part of the page, so it "
            "should stay in the hidden rows.",
            file=report,
        )
        for name, cases in drawn_cases():
            print("Rendering", name, flush=True)
            compare_images(directory, report, name, cases)
