# -*- coding: utf-8 -*-

import os

from PyPDFForm import Fields, PdfWrapper
from tests.support.checks import assert_same_pdf

# the user property naming an expected PDF that a test owns; reports carry it
# from pytest-xdist workers to the controller, which sees every owner
OWNED = "expected_pdf"
# the user property naming the expected PDF a test would own, so that a
# skipped test's expected PDF still has an owner
CANDIDATE = "expected_pdf_candidate"
# each expected PDF in this directory is named after the test that owns it
EXPECTED_DIR = os.path.join("pdf_samples", "expected")
# the characters of a parameter ID that a file name keeps as they are
KEPT_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_.-")


def repo_path(root, path):
    # the path relative to the repository, with / on every platform
    return os.path.relpath(path, root).replace(os.sep, "/")


def encode_id(value):
    # writes any other character as ~ and its UTF-8 bytes in lowercase hex, so
    # different IDs get different names, also on filesystems that ignore case
    return "".join(
        character if character in KEPT_CHARACTERS else f"~{character.encode().hex()}"
        for character in value
    )


def expected_pdf_path(root, node):
    # pdf_samples/expected/<directory under tests>/<module>/<test>[-<encoded ID>].pdf
    module = os.path.relpath(str(node.path), os.path.join(root, "tests"))
    name = node.originalname
    callspec = getattr(node, "callspec", None)
    if callspec is not None:
        name = f"{name}-{encode_id(callspec.id)}"
    return os.path.join(root, EXPECTED_DIR, os.path.splitext(module)[0], f"{name}.pdf")


class ExpectPdf:
    # compares a test's output with an expected PDF, and records the output to
    # write when expected PDFs are regenerated

    def __init__(self, node, root, standard_zlib):
        super().__init__()
        self.node = node
        self.root = root
        self.standard_zlib = standard_zlib
        # the expected PDF this test owns unless it passes a path
        self.path = expected_pdf_path(root, node)
        self.owned = None
        # the outputs to regenerate, by the path of their expected PDF
        self.outputs = {}
        # the outputs that differ from an expected PDF compared with same_as,
        # which a comparison run shows without regenerating that PDF
        self.mismatches = {}

    def __call__(
        self,
        stream,
        path=None,
        *,
        same_as=None,
        timestamped=False,
        encrypted=False,
        length_only=False,
    ):
        # the test owns and regenerates the expected PDF named after it, or path,
        # which only a PDF in docs/ needs; same_as is only compared, for
        # example one that another test owns
        _check_arguments(path, same_as, length_only)
        expected_path = (
            self._own(stream, path) if same_as is None else os.path.abspath(same_as)
        )

        with open(expected_path, "rb") as f:
            expected = f.read()

        try:
            if length_only:
                # the objects differ, for example because they are numbered
                # differently
                if self.standard_zlib:
                    assert len(stream) == len(expected)
            else:
                assert_same_pdf(
                    stream, expected, self.standard_zlib, timestamped, encrypted
                )
        except Exception:
            if same_as is not None:
                self.mismatches[expected_path] = stream
            raise

        if (timestamped or encrypted) and same_as is None:
            # a timestamped or encrypted PDF is regenerated only when it
            # changed
            del self.outputs[expected_path]

    def _own(self, stream, path):
        # records that the test owns the expected PDF named after it, or path,
        # and the output to regenerate it with, and gives its path
        expected_path = self.path if path is None else os.path.abspath(path)
        docs = os.path.normcase(os.path.join(self.root, "docs", ""))
        if path is not None and not os.path.normcase(expected_path).startswith(docs):
            msg = (
                "only an expected PDF in docs/ takes a path; the others are "
                "named after their test, so call expect_pdf without one"
            )
            raise ValueError(msg)
        if self.owned is not None:
            msg = "a test owns one expected PDF; compare other outputs with same_as"
            raise TypeError(msg)
        self.owned = expected_path
        self.node.user_properties.append((OWNED, repo_path(self.root, expected_path)))
        # recorded before comparing, so that a failing test is regenerated
        self.outputs[expected_path] = stream
        return expected_path


def _check_arguments(path, same_as, length_only):
    # expect_pdf takes path or same_as, and length_only only with same_as
    if length_only and same_as is None:
        msg = "length_only only applies to same_as"
        raise TypeError(msg)
    if path is not None and same_as is not None:
        msg = "expect_pdf takes either path or same_as"
        raise TypeError(msg)


def run_sample_template_library_test(
    pdf_samples,
    image_samples,
    sample_font_stream,
    expect_pdf,
    generate_appearance_streams=False,
    need_appearances=False,
):
    obj = (
        PdfWrapper(
            os.path.join(pdf_samples, "dummy.pdf"),
            generate_appearance_streams=generate_appearance_streams,
            need_appearances=need_appearances,
        )
        .register_font("new_font", sample_font_stream)
        .bulk_create_fields(
            [
                Fields.TextField(
                    name="new_text_field_widget",
                    page_number=1,
                    x=60,
                    y=710,
                ),
                Fields.CheckBoxField(
                    name="new_checkbox_widget",
                    page_number=1,
                    x=100,
                    y=600,
                ),
                Fields.RadioGroup(
                    name="new_radio_group",
                    page_number=1,
                    x=[50, 100, 150],
                    y=[50, 100, 150],
                ),
                Fields.DropdownField(
                    name="new_dropdown_widget",
                    page_number=1,
                    x=300,
                    y=710,
                    options=[
                        "foo",
                        "bar",
                        "foobar",
                    ],
                    font="new_font",
                ),
                Fields.ImageField(
                    name="new_image_widget",
                    page_number=1,
                    x=300,
                    y=200,
                ),
                Fields.SignatureField(
                    name="new_signature_wiget",
                    page_number=1,
                    x=300,
                    y=400,
                ),
            ]
        )
        .fill(
            {
                "new_text_field_widget": "test text",
                "new_checkbox_widget": True,
                "new_radio_group": 1,
                "new_dropdown_widget": "barfoo",
                "new_image_widget": os.path.join(image_samples, "sample_image.jpg"),
                "new_signature_wiget": os.path.join(
                    image_samples, "sample_signature.png"
                ),
            },
        )
    )

    obj.widgets["new_text_field_widget"].font = "new_font"
    obj.widgets["new_text_field_widget"].font_color = (1, 0, 0)

    # Currently alignment is not respected due to qpdf limitations
    # https://github.com/qpdf/qpdf/blob/503d401615a842f7c5220a3ee425f5db2f25f537/TODO.md#text-appearance-streams
    obj.widgets["new_text_field_widget"].alignment = 2

    obj.widgets["new_checkbox_widget"].size = 40
    obj.widgets["new_radio_group"].size = 50

    expect_pdf(obj.read())
