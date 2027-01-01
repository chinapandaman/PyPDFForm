import os

from PyPDFForm import DigitalSignature, PdfWrapper
from tests.support.builders import get_fingerprint, make_digital_id, make_signer
from tests.support.checks import (
    assert_image_button,
    assert_ready_to_sign,
    assert_signed_field,
    assert_signed_revisions,
)


def test_fill_text_check(static_pdfs, expect_pdf):
    filled = PdfWrapper(
        os.path.join(static_pdfs, "sample_template.pdf"),
    ).fill(
        {
            "test": "test_1",
            "check": True,
            "test_2": "test_2",
            "check_2": False,
            "test_3": "test_3",
            "check_3": True,
        },
        readonly=False,  # optional, set to True to make the filled PDF form read-only
    )

    expect_pdf(filled.read())


def test_fill_radio(static_pdfs, expect_pdf):
    filled = PdfWrapper(
        os.path.join(static_pdfs, "sample_template_with_radio_button.pdf"),
    ).fill(
        {
            "radio_1": 0,
            "radio_2": 1,
            "radio_3": 2,
        },
        readonly=False,  # optional, set to True to make the filled PDF form read-only
    )

    expect_pdf(filled.read())


def test_fill_dropdown(static_pdfs, expect_pdf):
    filled = PdfWrapper(
        os.path.join(static_pdfs, "sample_template_with_dropdown.pdf"),
    ).fill(
        {"dropdown_1": 1},
        readonly=False,  # optional, set to True to make the filled PDF form read-only
    )

    expect_pdf(filled.read())


def test_fill_dropdown_via_str(static_pdfs, expected_pdfs, expect_pdf):
    expected_path = os.path.join(
        expected_pdfs, "doc_examples", "lib", "test_fill", "test_fill_dropdown.pdf"
    )

    filled = PdfWrapper(
        os.path.join(static_pdfs, "sample_template_with_dropdown.pdf"),
    ).fill(
        {"dropdown_1": "bar"},
        readonly=False,  # optional, set to True to make the filled PDF form read-only
    )

    expect_pdf(filled.read(), same_as=expected_path)


def test_fill_sig_digital_id(static_pdfs, tmp_path):
    # the password that the example asks for with getpass
    identity_path = os.path.join(tmp_path, "signer.p12")
    with open(identity_path, "wb") as f:
        f.write(make_digital_id(*make_signer("Jane Roe"), password=b"secret"))

    identity = DigitalSignature(identity_path, password="secret")
    signed = PdfWrapper(
        os.path.join(static_pdfs, "sample_template_with_signature.pdf"),
    ).fill(
        {"signature": identity},
        readonly=False,  # optional, set to True to make the filled PDF form read-only
    )

    assert_signed_field(signed.read(), "signature", get_fingerprint("Jane Roe"))
    assert signed.data == {"signature": None}


def test_fill_sig_without_password(static_pdfs, tmp_path):
    identity_path = os.path.join(tmp_path, "signer.p12")
    with open(identity_path, "wb") as f:
        f.write(make_digital_id(*make_signer("Jane Roe")))

    signed = PdfWrapper(
        os.path.join(static_pdfs, "sample_template_with_signature.pdf"),
    ).fill(
        {"signature": identity_path},
    )

    assert_signed_field(signed.read(), "signature", get_fingerprint("Jane Roe"))


def test_fill_and_sign(static_pdfs, tmp_path):
    identity_path = os.path.join(tmp_path, "signer.p12")
    with open(identity_path, "wb") as f:
        f.write(make_digital_id(*make_signer("Jane Roe"), password=b"secret"))

    identity = DigitalSignature(identity_path, password="secret")
    signed = PdfWrapper(
        os.path.join(static_pdfs, "sample_template_with_full_key.pdf"),
        generate_appearance_streams=True,
    ).fill(
        {
            "Nom Prénom P5": "Jane Roe",
            "Fait à": "Paris",
            "Signature17": identity,
        },
    )

    stream = signed.read()
    assert_signed_field(stream, "Signature17", get_fingerprint("Jane Roe"))
    # the values are in the PDF that the signature covers, with appearance
    # streams, so no viewer draws them
    assert_ready_to_sign(stream)
    assert PdfWrapper(stream).data["Nom Prénom P5"] == "Jane Roe"
    assert PdfWrapper(stream).data["Fait à"] == "Paris"


def test_fill_sig_several_signers(static_pdfs, tmp_path):
    # the passwords that the example asks for with getpass
    paths = {}
    for name, signer in (("john", "John Doe"), ("jane", "Jane Roe")):
        paths[name] = os.path.join(tmp_path, f"{name}.p12")
        with open(paths[name], "wb") as f:
            f.write(make_digital_id(*make_signer(signer), password=name.encode()))

    john = DigitalSignature(paths["john"], password="john")
    jane = DigitalSignature(paths["jane"], password="jane")
    signed = PdfWrapper(
        os.path.join(static_pdfs, "sample_template_with_full_key.pdf")
    ).fill(
        {
            "Signature17": john,
            "Signature19": jane,
        },
    )

    assert_signed_revisions(
        signed.read(),
        [
            ("Signature17", get_fingerprint("John Doe")),
            ("Signature19", get_fingerprint("Jane Roe")),
        ],
    )


def test_fill_sig(static_pdfs, image_samples, expect_pdf):
    pdf = PdfWrapper(os.path.join(static_pdfs, "sample_template_with_signature.pdf"))
    pdf.widgets["signature"].draw_on_page = True
    pdf.fill(
        {"signature": os.path.join(image_samples, "sample_signature.png")},
        readonly=False,  # optional, set to True to make the filled PDF form read-only
    )

    expect_pdf(pdf.read())

    pdf2 = PdfWrapper(os.path.join(static_pdfs, "sample_template_with_signature.pdf"))
    pdf2.widgets["signature"].draw_on_page = True
    with open(os.path.join(image_samples, "sample_signature.png"), "rb+") as sig:
        pdf2.fill(
            {"signature": sig},
            readonly=False,  # optional, set to True to make the filled PDF form read-only
        )

    assert pdf2.read() == pdf.read()

    pdf3 = PdfWrapper(os.path.join(static_pdfs, "sample_template_with_signature.pdf"))
    pdf3.widgets["signature"].draw_on_page = True
    with open(os.path.join(image_samples, "sample_signature.png"), "rb+") as sig:
        pdf3.fill(
            {"signature": sig.read()},
            readonly=False,  # optional, set to True to make the filled PDF form read-only
        )

    assert pdf3.read() == pdf.read()


def test_fill_sig_ratio(static_pdfs, image_samples, expect_pdf):
    pdf = PdfWrapper(
        os.path.join(static_pdfs, "sample_template_with_signature.pdf"),
    )
    pdf.widgets["signature"].draw_on_page = True
    pdf.widgets["signature"].preserve_aspect_ratio = False
    pdf.fill(
        {"signature": os.path.join(image_samples, "sample_signature.png")},
        readonly=False,  # optional, set to True to make the filled PDF form read-only
    )

    expect_pdf(pdf.read())


def test_fill_image(static_pdfs, image_samples, expect_pdf):
    filled = PdfWrapper(
        os.path.join(static_pdfs, "sample_template_with_image_field.pdf"),
    ).fill(
        {"image_1": os.path.join(image_samples, "sample_image.jpg")},
        readonly=False,  # optional, set to True to make the filled PDF form read-only
    )

    expect_pdf(filled.read())

    with open(os.path.join(image_samples, "sample_image.jpg"), "rb+") as img:
        filled2 = PdfWrapper(
            os.path.join(static_pdfs, "sample_template_with_image_field.pdf"),
        ).fill(
            {"image_1": img},
            readonly=False,  # optional, set to True to make the filled PDF form read-only
        )

    assert filled2.read() == filled.read()

    with open(os.path.join(image_samples, "sample_image.jpg"), "rb+") as img:
        filled3 = PdfWrapper(
            os.path.join(static_pdfs, "sample_template_with_image_field.pdf"),
        ).fill(
            {"image_1": img.read()},
            readonly=False,  # optional, set to True to make the filled PDF form read-only
        )

    assert filled3.read() == filled.read()


def test_fill_image_ratio(static_pdfs, image_samples, expect_pdf):
    pdf = PdfWrapper(os.path.join(static_pdfs, "sample_template_with_image_field.pdf"))
    pdf.widgets["image_1"].preserve_aspect_ratio = True
    pdf.fill(
        {"image_1": os.path.join(image_samples, "sample_image.jpg")},
    )

    expect_pdf(pdf.read())


def test_fill_image_replace(static_pdfs, image_samples, tmp_path):
    template = os.path.join(static_pdfs, "sample_template_with_image_field.pdf")
    output = os.path.join(tmp_path, "output.pdf")
    png = os.path.join(image_samples, "sample_png_image.png")
    PdfWrapper(template).fill(
        {"image_1": os.path.join(image_samples, "sample_image.jpg")},
    ).write(output)

    replaced = PdfWrapper(output).fill(
        {"image_1": png},
    )

    # the field shows the PNG, stretched inside its border, instead
    with open(template, "rb") as f:
        assert_image_button(
            replaced.read(), f.read(), "image_1", png, (2, 2, 226.626, 149.158)
        )


def test_fill_image_draw_on_page(static_pdfs, image_samples, expect_pdf):
    pdf = PdfWrapper(os.path.join(static_pdfs, "sample_template_with_image_field.pdf"))
    pdf.widgets["image_1"].draw_on_page = True
    pdf.fill(
        {"image_1": os.path.join(image_samples, "sample_image.jpg")},
    )

    expect_pdf(pdf.read())
    assert "image_1" not in PdfWrapper(pdf.read()).widgets
