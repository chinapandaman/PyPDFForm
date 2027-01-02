import base64
import gc
import json
import os
import re
import subprocess
import sys
import zlib
from datetime import datetime, timedelta, timezone
from decimal import localcontext
from functools import partial
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import pikepdf
import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    NullObject,
    TextStringObject,
)
from reportlab.lib.utils import ImageReader
from typer.testing import CliRunner

from PyPDFForm import (
    BlankPage,
    CacheControl,
    Fields,
    InvalidInputError,
    InvalidOperationError,
    OutputError,
    PdfArray,
    PdfWrapper,
    RawElements,
    UnsupportedFeatureError,
)
from PyPDFForm._cli.root import cli_app
from PyPDFForm._lib.backends.reportlab import fonts as reportlab_fonts
from PyPDFForm._lib.core.pdf_names import TU, Parent, V
from PyPDFForm._lib.model.digital_signature import DigitalSignature
from PyPDFForm._lib.model.widgets.radio import Radio
from PyPDFForm._lib.operations.inspect import get_widgets_by_page
from PyPDFForm._lib.operations.prepare.checkbox import CheckBoxWidget
from PyPDFForm._lib.operations.prepare.radio import RadioWidget
from PyPDFForm._lib.operations.sign import sign_field
from PyPDFForm._lib.pdf.fields.keys import get_widget_key
from PyPDFForm._lib.pdf.fields.values import is_unchanged
from PyPDFForm._lib.pdf.resources.content_names import ContentNames
from tests.support.builders import (
    CUSTOM,
    add_content,
    add_extra_operands,
    add_free_text,
    all_on_membership,
    any_on_membership,
    below_unnamed_parent,
    below_unnamed_parent_cycle,
    build_cross_page_reset_chain,
    build_named_destination_bytes,
    build_named_destination_link,
    build_named_destination_tables,
    change_widgets,
    color_key_png,
    drawing_images,
    drawing_signatures,
    drop_page,
    drop_page_from_copies,
    edit_pdf,
    font_resources,
    get_field,
    get_fingerprint,
    graphics_state_resources,
    gray_tiff,
    hidden_group,
    hide_target_form,
    javascript,
    make_digital_id,
    make_form,
    make_resource,
    make_signer,
    negated_membership,
    page_annotations,
    palette_key_png,
    pixels_png,
    rename_font,
    samples_png,
    save,
    set_default_appearance,
    set_flags,
    shown_group,
    text_fields,
    under_parents,
    use_font,
    viewed_off_group,
    with_appearance_block_last,
    with_appearance_content,
    with_appearance_form_content,
    with_appearance_graphics_state,
    with_appearance_states,
    with_appended_appearance,
    with_appended_revision,
    with_changed_byte,
    with_contents_bytes,
    with_copied_icon,
    with_drawing_graphics_state,
    with_empty_widget_kids,
    with_encryption,
    with_field_entry,
    with_flagged_kid_widget,
    with_flipped_contents_byte,
    with_flipped_images,
    with_font_name,
    with_form_entry,
    with_gray_rollover,
    with_icon_states,
    with_image_icons,
    with_indirect_entry,
    with_kids_array_cycle,
    with_marked_appearance,
    with_marked_drawing,
    with_names_of_same_text,
    with_nested_unnamed_kids,
    with_notes,
    with_optional_appearance_form,
    with_optional_icon,
    with_optional_images,
    with_optional_widget,
    with_page_content,
    with_raw_names,
    with_registered_groups,
    with_renamed_in_revision,
    with_renamed_xobject,
    with_resigned,
    with_resigned_around_contents,
    with_reversed_contents,
    with_rewrite,
    with_shared_button,
    with_shared_empty_kids,
    with_split_widgets,
    with_trailing_bytes,
    with_unnamed_kid_cycle,
    with_unnamed_widget_parent,
    with_unused_group,
    with_value_above,
    with_wrapped_contents,
    without_field_entry,
    without_icon_use,
    without_soft_masks,
)
from tests.support.checks import (
    assert_cli_error,
    assert_drawn_image,
    assert_drawn_raw_images,
    assert_error_category,
    assert_image_button,
    assert_ready_to_sign,
    assert_signature_widget,
    assert_signed_field,
    count_font_files,
    describe_annotations,
    describe_catalog,
    describe_encryption,
    describe_widget_entries,
    find_widget,
    font_of_widget,
    get_appearance_operations,
    get_extensions,
    get_font_resources,
    get_full_name,
    get_icon_images,
    get_kid_flags,
    get_link_targets,
    get_name_bytes,
    get_own_fonts,
    get_page_images,
    get_resource_uses,
    get_used_fonts,
    rename_uses,
    split_default_appearances,
)
from tests.support.corpus import read_pdf

# a name that isn't UTF-8, which pypdf reads as GBK and writes in UTF-8; it is
# as long as /Alias1, which tests write it as first
GBK_NAME = b"/F\xba\xdaabc"


def test_encrypted_edit_pdf_form(issue_pdf_directory, expect_pdf):
    obj = PdfWrapper(os.path.join(issue_pdf_directory, "437.pdf"))
    obj = obj.fill(obj.sample_data)
    expect_pdf(obj.read(), encrypted=True)


def test_fill_image(issue_pdf_directory, image_samples, expect_pdf):
    # ImageSign keeps its widget, its JavaScript and the Hide action after it,
    # and shows the image in its full bounds (/IF/FB true)
    with open(os.path.join(issue_pdf_directory, "560.pdf"), "rb") as f:
        template = f.read()
    image = os.path.join(image_samples, "sample_image.jpg")
    obj = PdfWrapper(template)
    obj = obj.fill({"ImageSign": image})
    expect_pdf(obj.read())

    assert_image_button(
        obj.read(), template, "ImageSign", image, PPF_2346_ICON_AREAS["560"]
    )


def test_ppf_627_schema(issue_pdf_directory):
    obj = PdfWrapper(os.path.join(issue_pdf_directory, "PPF-627.pdf"))

    assert obj.schema["properties"]["S1 GF 7"]["maximum"] == 3


def test_ppf_627_fill_1(issue_pdf_directory, expect_pdf):
    obj = PdfWrapper(os.path.join(issue_pdf_directory, "PPF-627.pdf")).fill(
        {"S1 GF 7": 1}
    )

    expect_pdf(obj.read())


def test_ppf_2234_checkbox_field_value(sejda_template, assert_widgets_match_output):
    key = "date_of_this_bill"
    stream = sejda_template
    for value, state in ((True, "/Yes"), (False, "/Off")):
        form = PdfWrapper(stream).fill({key: value})
        stream = form.read()
        fields = PdfReader(BytesIO(stream)).get_fields()
        assert fields is not None
        field = fields[key]
        widget = field["/Kids"][0].get_object()
        assert field["/V"] == widget["/AS"] == state
        assert_widgets_match_output(form)


def test_ppf_2100_refill_inline_widget(issue_pdf_directory, assert_catalog_fields):
    # saved by PyPDFForm before PPF-2100 after checking check_2 and removing
    # test_2: check_2's widget is inline in /Annots, with a copy in /Fields
    path = os.path.join(issue_pdf_directory, "PPF-2100.pdf")
    reader = PdfReader(path)
    assert not isinstance(reader.pages[1]["/Annots"][0], IndirectObject)
    assert (reader.get_fields() or {})["check_2"]["/V"] == "/Yes"
    names = ["test", "check", "check_2", "test_3", "check_3"]

    stream = PdfWrapper(path).fill({"check_2": False}).read()

    assert_catalog_fields(stream, names)
    assert (PdfReader(BytesIO(stream)).get_fields() or {})["check_2"]["/V"] == "/Off"
    # an unchecked checkbox reads False or None
    assert not PdfWrapper(stream).data["check_2"]

    # saving it again keeps one entry per field
    assert_catalog_fields(PdfWrapper(stream).read(), names)


def test_ppf_2100_inline_parent(issue_pdf_directory, assert_catalog_fields):
    # saved by PyPDFForm before PPF-2100: the widget's /Parent is inline with
    # /V old, and /Fields has a copy of it
    path = os.path.join(issue_pdf_directory, "PPF-2100-inline-parent.pdf")
    widget = PdfReader(path).pages[0]["/Annots"][0].get_object()
    assert not isinstance(widget.raw_get(Parent), IndirectObject)

    stream = PdfWrapper(path).fill({"name": "new"}).read()

    assert_catalog_fields(stream, ["name"])
    reader = PdfReader(BytesIO(stream))
    assert (reader.get_fields() or {})["name"]["/V"] == "new"
    widget = reader.pages[0]["/Annots"][0].get_object()
    assert widget.raw_get(Parent) == reader.root_object["/AcroForm"]["/Fields"][0]


@pytest.mark.parametrize(
    ("inline_actions", "expected_format"),
    [
        (None, "format_copy();"),
        (
            lambda: DictionaryObject(
                {NameObject("/F"): javascript("format_inline();")}
            ),
            "format_inline();",
        ),
        (NullObject, "format_copy();"),
        (
            lambda: DictionaryObject(
                {NameObject("/C"): NullObject(), NameObject("/TU"): NullObject()}
            ),
            "format_copy();",
        ),
    ],
    ids=["copy", "both", "null", "null_entries"],
)
def test_ppf_2100_inline_parent_keeps_catalog_entries(
    issue_pdf_directory, inline_actions, expected_format
):
    # the copy in /Fields has calculation and format actions and a tooltip,
    # and is in the calculation order; the inline parent has no /AA, or a
    # null /TU with its own format action, a null /AA, or null triggers, and
    # null entries count as absent
    writer = PdfWriter(
        clone_from=os.path.join(issue_pdf_directory, "PPF-2100-inline-parent.pdf")
    )
    acroform = writer.root_object["/AcroForm"]
    copy = acroform["/Fields"][0]
    copy.get_object()[NameObject("/AA")] = DictionaryObject(
        {
            NameObject("/C"): javascript("calculate();"),
            NameObject("/F"): javascript("format_copy();"),
        }
    )
    copy.get_object()[NameObject(TU)] = TextStringObject("tooltip")
    acroform[NameObject("/CO")] = ArrayObject([copy])
    inline = writer.pages[0]["/Annots"][0].get_object()[Parent]
    if inline_actions is not None:
        inline[NameObject("/AA")] = inline_actions()
        inline[NameObject(TU)] = NullObject()
    with BytesIO() as f:
        writer.write(f)
        stream = f.getvalue()

    reader = PdfReader(BytesIO(PdfWrapper(stream).read()))

    acroform = reader.root_object["/AcroForm"]
    field = acroform["/Fields"][0]
    assert reader.pages[0]["/Annots"][0].get_object().raw_get(Parent) == field
    assert acroform["/CO"][0] == field
    actions = field.get_object()["/AA"]
    assert actions["/C"]["/JS"] == "calculate();"
    # the inline parent's action wins for a trigger both have
    assert actions["/F"]["/JS"] == expected_format
    assert field.get_object()[TU] == "tooltip"
    assert field.get_object()[V] == "old"


def test_ppf_2100_stale_page_reference(
    issue_pdf_directory, assert_catalog_fields, assert_page_ownership
):
    # page 1's widget has a /P naming page 2; the page listing it decides which
    # copy it reuses, and the copy keeps its /P
    writer = PdfWriter(
        clone_from=os.path.join(issue_pdf_directory, "PPF-2100-hide-target.pdf")
    )
    page_1, page_2 = writer.pages
    page_1["/Annots"][0].get_object()[NameObject("/P")] = page_2.indirect_reference
    with BytesIO() as f:
        writer.write(f)
        stream = PdfWrapper(f.getvalue()).read()

    assert_catalog_fields(stream, ["shared"])
    assert_page_ownership(stream)
    reader = PdfReader(BytesIO(stream))
    target = reader.root_object["/OpenAction"].raw_get("/T")
    assert list(reader.pages[1]["/Annots"]) == [target]


def test_ppf_2100_inline_fields_keep_version(issue_pdf_directory):
    with open(
        os.path.join(issue_pdf_directory, "PPF-2100-inline-parent.pdf"), "rb"
    ) as f:
        stream = f.read().replace(b"%PDF-1.3", b"%PDF-1.7", 1)

    assert PdfWrapper(stream).version == "1.7"


@pytest.mark.parametrize(
    "edit", [None, set_flags, drop_page], ids=["saved", "edited", "widgets"]
)
def test_ppf_2100_hide_target(issue_pdf_directory, assert_catalog_fields, edit):
    # each page widget reuses the copy whose /P is its page, even if the widget
    # was changed or lost its own /P
    stream = PdfWrapper(hide_target_form(issue_pdf_directory, edit)).read()

    assert_catalog_fields(stream, ["shared"])
    reader = PdfReader(BytesIO(stream))
    target = reader.root_object["/OpenAction"].raw_get("/T")
    assert list(reader.pages[1]["/Annots"]) == [target]
    assert target.get_object().raw_get("/P") == reader.pages[1].indirect_reference
    if edit is set_flags:
        assert target.get_object()["/F"] == 4


def test_ppf_2100_ambiguous_inline_widgets(issue_pdf_directory):
    # without /P on the page widgets and their copies, each page widget matches
    # both copies, so neither copy is reused and the Hide action keeps its
    # target
    stream = PdfWrapper(
        hide_target_form(issue_pdf_directory, drop_page_from_copies)
    ).read()

    reader = PdfReader(BytesIO(stream))
    target = reader.root_object["/OpenAction"].raw_get("/T")
    widgets = [page["/Annots"][0] for page in reader.pages]
    assert target not in widgets
    assert all(widget in widget.get_object()["/Parent"]["/Kids"] for widget in widgets)


def test_ppf_2100_fill_inline_signature(
    issue_pdf_directory, image_samples, assert_catalog_fields
):
    # saved by PyPDFForm before PPF-2100 after removing a text field from page
    # 2: the signature widget is inline, and /Fields has a copy of it
    path = os.path.join(issue_pdf_directory, "PPF-2100-inline-signature.pdf")
    assert not isinstance(PdfReader(path).pages[1]["/Annots"][0], IndirectObject)

    pdf = PdfWrapper(path)
    pdf.widgets["signature"].draw_on_page = True
    stream = pdf.fill(
        {"signature": os.path.join(image_samples, "sample_image.jpg")}
    ).read()

    assert_catalog_fields(stream, ["text_1"])
    assert list(PdfReader(BytesIO(stream)).get_fields() or {}) == ["text_1"]


def test_ppf_2128_remove_hidden_button(issue_pdf_directory):
    # ImageSign runs JavaScript and then hides the LoadImage button by name
    def get_action(stream):
        page = PdfReader(BytesIO(stream)).pages[0]
        return next(
            annot.get_object()["/A"]
            for annot in page_annotations(page)
            if annot.get_object().get("/T") == "ImageSign"
        )

    obj = PdfWrapper(os.path.join(issue_pdf_directory, "560.pdf"))
    script = get_action(obj.read())["/JS"]
    assert get_action(obj.read())["/Next"] == {"/S": "/Hide", "/T": "LoadImage"}

    action = get_action(obj.remove_fields(["LoadImage"]).read())

    assert action["/S"] == "/JavaScript"
    assert action["/JS"] == script
    # the Hide does nothing, and stays so that the chain keeps its shape
    assert action["/Next"] == {"/S": "/Hide", "/T": []}


@pytest.mark.parametrize(
    "options",
    [{}, {"need_appearances": True}, {"generate_appearance_streams": True}],
    ids=["default", "need-appearances", "generate-appearance-streams"],
)
def test_ppf_2153_malformed_appearance_dictionaries(
    template_filled_stream, options, assert_valid_appearances
):
    # test_2's appearance dictionary has no /N, and check_2's appearance state
    # names a state that its appearance doesn't have
    template = change_widgets(
        template_filled_stream,
        {
            "test_2": lambda annot: setattr(
                annot, "AP", pikepdf.Dictionary(D=annot.AP.N)
            ),
            "check_2": lambda annot: setattr(annot, "AS", pikepdf.Name("/Missing")),
        },
    )
    with pytest.raises(AssertionError):
        assert_valid_appearances(template)

    for data in (None, {"test": "new"}, {"test_2": "new"}):
        form = PdfWrapper(template, **options)
        output = (form.fill(data) if data else form).read()

        assert_valid_appearances(output)
        # viewers draw test_2 from its value, unless the generator draws it
        assert ("/AP" in find_widget(output, "test_2")) == (
            "generate_appearance_streams" in options
        )
        # the state that check_2's value names, which PyPDFForm reads
        assert find_widget(output, "check_2")["/AS"] == "/Yes"
        assert PdfWrapper(output).data["check_2"] is True


@pytest.mark.parametrize(
    "options",
    [{}, {"need_appearances": True}, {"generate_appearance_streams": True}],
    ids=["default", "need-appearances", "generate-appearance-streams"],
)
def test_ppf_2239_checkbox_without_appearance(
    template_filled_stream, options, assert_widgets_match_output
):
    def change(annot):
        del annot.AP
        annot.AS = pikepdf.Name("/Missing")

    template = change_widgets(template_filled_stream, {"check_2": change})
    form = PdfWrapper(template, **options)
    assert form.data["check_2"] is True

    widget = find_widget(form.read(), "check_2")

    assert "/AP" not in widget
    assert widget["/AS"] == widget["/V"] == "/Yes"
    assert_widgets_match_output(form)


@pytest.mark.parametrize(
    ("choices", "index"),
    [
        (["Cherry", "Pear"], None),
        (["Banana", "Apple"], 0),
        (["Cherry", "Apple", "Banana"], 2),
        (["Banana"], 0),
        (["Cherry"], None),
        ([("Bananas", "Banana"), "Apple"], 0),
        ([("Banana", "x"), "Apple", "Banana"], 2),
        (["Banana", "Banana"], 1),
    ],
    ids=[
        "replaced",
        "reordered",
        "inserted-before",
        "shortened",
        "shortened-without",
        "renamed",
        "export-over-display",
        "duplicated",
    ],
)
@pytest.mark.parametrize(
    "options",
    [{}, {"need_appearances": True}, {"generate_appearance_streams": True}],
    ids=["default", "need-appearances", "generate-appearance-streams"],
)
def test_ppf_2155_dropdown_selection_follows_new_choices(
    choices, index, options, assert_widgets_match_output
):
    # Banana is selected at index 1
    form = (
        PdfWrapper(BlankPage(), **options)
        .bulk_create_fields(
            [Fields.DropdownField("choice", 1, 20, 20, options=["Apple", "Banana"])]
        )
        .fill({"choice": 1})
    )
    form.widgets["choice"].choices = choices
    assert form.data["choice"] == index

    output = form.read()
    field = find_widget(output, "choice")
    exports = [each[0] for each in field["/Opt"]]
    assert form.data["choice"] == PdfWrapper(output).data["choice"] == index
    if index is None:
        assert "/V" not in field
        assert "/I" not in field
    else:
        assert field["/V"] == exports[index] == "Banana"
        assert field["/I"] == [index]
    assert_widgets_match_output(form)

    # a later fill selects as before
    output = form.fill({"choice": 0}).read()
    assert PdfWrapper(output).data["choice"] == 0
    assert find_widget(output, "choice")["/V"] == exports[0]


def test_ppf_2155_unselected_value_names_new_choice(assert_widgets_match_output):
    # Cherry is no option, so the dropdown reads as unselected, while /I
    # still points at Apple
    template = change_widgets(
        PdfWrapper(BlankPage())
        .bulk_create_fields(
            [Fields.DropdownField("choice", 1, 20, 20, options=["Apple", "Banana"])]
        )
        .read(),
        {"choice": lambda annot: setattr(annot, "V", pikepdf.String("Cherry"))},
    )
    form = PdfWrapper(template)
    assert form.data["choice"] is None

    # reading takes the selection the value names among the new choices
    form.widgets["choice"].choices = ["Pear", "Cherry"]
    output = form.read()
    field = find_widget(output, "choice")
    assert form.data["choice"] == PdfWrapper(output).data["choice"] == 1
    assert field["/V"] == "Cherry"
    assert field["/I"] == [1]
    assert_widgets_match_output(form)
    # the PDF holds it, so filling doesn't write it again
    assert is_unchanged(form.widgets["choice"])

    # a value that names no new option either, such as typed text, is kept
    form = PdfWrapper(template)
    form.widgets["choice"].choices = ["Pear", "Plum"]
    output = form.read()
    assert form.data["choice"] is PdfWrapper(output).data["choice"] is None
    assert find_widget(output, "choice")["/V"] == "Cherry"
    assert_widgets_match_output(form)


@pytest.mark.parametrize(
    "choices",
    [[("Bananas", "b"), "Apple"], [("Banana", "b"), "Cherry"]],
    ids=["renamed", "other-option-changed"],
)
def test_ppf_2155_displayed_text_value(choices, assert_widgets_match_output):
    # earlier versions filled the displayed text, without /I, which reads as
    # Banana
    def set_displayed_text(annot):
        annot.V = pikepdf.String("Banana")
        del annot["/I"]

    template = change_widgets(
        PdfWrapper(BlankPage())
        .bulk_create_fields(
            [
                Fields.DropdownField(
                    "choice", 1, 20, 20, options=[("Banana", "b"), "Apple"]
                )
            ]
        )
        .read(),
        {"choice": set_displayed_text},
    )
    form = PdfWrapper(template)
    assert form.data["choice"] == 0

    # new choices remove the appearance, so the export value is written for
    # viewers, whether or not the displayed text still matches
    form.widgets["choice"].choices = choices
    output = form.read()
    field = find_widget(output, "choice")
    assert form.data["choice"] == PdfWrapper(output).data["choice"] == 0
    assert field["/V"] == "b"
    assert field["/I"] == [0]
    assert_widgets_match_output(form)


# each property that queues a hook, with the field it is changed on
PPF_2159_PROPERTIES = [
    ("text", "x", 50),
    ("text", "y", 50),
    ("text", "width", 150),
    ("text", "height", 30),
    ("text", "readonly", True),
    ("text", "required", True),
    ("text", "hidden", True),
    ("text", "tooltip", "tip"),
    ("text", "on_hovered_over_javascript", "app.alert(1)"),
    ("text", "on_hovered_off_javascript", "app.alert(1)"),
    ("text", "on_mouse_pressed_javascript", "app.alert(1)"),
    ("text", "on_mouse_released_javascript", "app.alert(1)"),
    ("text", "on_focused_javascript", "app.alert(1)"),
    ("text", "on_blurred_javascript", "app.alert(1)"),
    ("text", "font", "registered"),
    ("text", "font_size", 20),
    ("text", "font_color", (1, 0, 0)),
    ("text", "comb", True),
    ("text", "alignment", 2),
    ("text", "multiline", True),
    ("text", "max_length", 5),
    ("check", "size", 30),
    ("radio", "size", 30),
    ("choice", "choices", ["x", "y"]),
]


@pytest.mark.parametrize(
    ("key", "name", "value"),
    PPF_2159_PROPERTIES,
    ids=[f"{key}-{name}" for key, name, _ in PPF_2159_PROPERTIES],
)
def test_ppf_2159_property_changes_skip_notes_with_field_name(
    key,
    name,
    value,
    sample_font_stream,
    assert_annotations_preserved,
    assert_widgets_match_output,
):
    # each field has a note by an author named like it, whose pop-up reads
    # the name through its /Parent
    keys = ["text", "check", "radio", "choice"]
    template = (
        PdfWrapper(BlankPage())
        .bulk_create_fields(
            [
                Fields.TextField("text", 1, 20, 20),
                Fields.CheckBoxField("check", 1, 20, 100),
                Fields.RadioGroup("radio", 1, [20, 60], [200, 200]),
                Fields.DropdownField("choice", 1, 20, 300, options=["a", "b"]),
            ]
        )
        .read()
    )
    form = PdfWrapper(with_notes(template, keys)).register_font(
        "registered", sample_font_stream
    )
    before = form.read()

    # only the field's widgets change, and a font change doesn't raise for
    # the note's missing /DA
    setattr(form.widgets[key], name, value)
    after = form.read()
    assert_annotations_preserved(before, after, [key])
    assert describe_annotations(after, ()) != describe_annotations(before, ())
    assert_widgets_match_output(form)


@pytest.mark.parametrize("first", [False, True], ids=["note-after", "note-before"])
@pytest.mark.parametrize("key", ["text", "radio"])
def test_ppf_2159_rename_skips_note_with_field_name(
    key, first, assert_annotations_preserved, assert_widgets_match_output
):
    # the field has a note by an author named like it, listed before or
    # after the field's widgets, whose pop-up reads the name through its
    # /Parent
    template = (
        PdfWrapper(BlankPage())
        .bulk_create_fields(
            [
                Fields.TextField("text", 1, 20, 20),
                Fields.RadioGroup("radio", 1, [20, 60], [200, 200]),
            ]
        )
        .read()
    )
    form = PdfWrapper(with_notes(template, [key], first))
    before = form.read()

    # the note isn't the first occurrence of the key, so the field is
    # renamed, and the note keeps its author
    form.update_widget_key(key, "renamed").commit_widget_key_updates()
    after = form.read()
    assert "renamed" in form.widgets
    assert key not in form.widgets
    assert_annotations_preserved(before, after, [key, "renamed"])
    assert_widgets_match_output(form)


@pytest.mark.parametrize(
    "default_appearance",
    ["/F1 12 Tf 0 g", "/F1 12 Tf 0 g 0 0"],
    ids=["complete", "trailing-operands"],
)
@pytest.mark.parametrize("where", ["field", "document", "note"])
def test_ppf_2200_register_font_skips_names_in_use(
    where, default_appearance, sample_font_stream
):
    # the form has no fonts, but uses /F1, so a viewer draws that text in a
    # fallback font; viewers such as Poppler ignore the extra "0 0" at the end
    template = (
        PdfWrapper(BlankPage())
        .bulk_create_fields([Fields.TextField("a", 1, 100, 600)])
        .read()
    )
    form = PdfWrapper(edit_pdf(template, use_font(where, default_appearance)))
    assert get_font_resources(form.read()) == {}

    # the new font gets the next name, so /F1 stays missing
    form.register_font("Bold", sample_font_stream)
    assert get_font_resources(form.read()) == {"/F2": "LiberationSerif-BoldItalic"}


@pytest.mark.parametrize(
    "name",
    [b"/#BA#DA", b"/F\xba\xdaabc", b"/Caf\xe9ab"],
    ids=["gbk-escaped", "gbk", "latin-1"],
)
@pytest.mark.parametrize("change", ["none", "fill", "font-size"])
def test_ppf_2201_saving_keeps_font_with_name_not_in_utf_8(
    font_form, assert_widgets_match_output, name, change
):
    # the form's font has a name that isn't UTF-8, which pypdf changes
    # whenever it writes the PDF, so the field used to lose its font
    stream = with_font_name(font_form("Regular").read(), name)
    assert get_used_fonts(stream) == ["Regular"]

    form = PdfWrapper(stream)
    if change == "fill":
        form.fill({"field_0": "hello"})
    elif change == "font-size":
        form.widgets["field_0"].font_size = 20

    # the font gets a plain name, and so does the field
    output = form.read()
    assert get_font_resources(output) == {"/F1": "LiberationSerif-Regular"}
    assert get_used_fonts(output) == ["Regular"]
    assert form.widgets["field_0"].font == "/F1"
    assert_widgets_match_output(form)


def test_ppf_2201_saving_keeps_fonts_with_names_of_same_text(
    font_form, assert_widgets_match_output
):
    # pypdf reads the names of the two fonts as the same text, so the PDF it
    # wrote used to keep only one of them
    stream = with_names_of_same_text(font_form("Regular", "Bold").read())
    assert get_used_fonts(stream) == ["Regular", "Bold"]

    form = PdfWrapper(stream).fill({"field_0": "a", "field_1": "b"})
    assert get_used_fonts(form.read()) == ["Regular", "Bold"]
    assert_widgets_match_output(form)


def test_ppf_2201_merge_and_pages_keep_fonts_of_changed_form(font_form):
    # merging and extracting pages kept such fonts only for a form that
    # wasn't changed first, such as by filling it
    stream = with_names_of_same_text(font_form("Regular", "Bold").read())
    form = PdfWrapper(stream).fill({"field_0": "a", "field_1": "b"})

    merged = PdfArray([form, font_form("Italic")]).merge().pdf
    assert get_used_fonts(merged.read()) == ["Regular", "Bold", "Italic"]
    assert get_used_fonts(form.pages[0].read()) == ["Regular", "Bold"]


def test_ppf_2201_inline_fields_keep_font_with_name_not_in_utf_8(
    issue_pdf_directory, assert_widgets_match_output
):
    # the form has an inline widget, which is shared with pypdf, so the font
    # is renamed before that
    with open(os.path.join(issue_pdf_directory, "PPF-2100.pdf"), "rb") as f:
        stream = edit_pdf(f.read(), rename_font("/Arial", "/AAAAA"))
    form = PdfWrapper(stream.replace(b"/AAAAA", b"/Ari\xe9l"))

    output = form.read()
    assert get_font_resources(output)[form.widgets["test"].font] == "Arial"
    assert_widgets_match_output(form)


def test_ppf_2201_inline_parent_keeps_font_with_name_not_in_utf_8(
    issue_pdf_directory, assert_widgets_match_output
):
    # the field's /DA is in its parent, which the widget has inline, and in
    # the parent's copy in the field tree
    def add_font(pdf):
        font = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name.Font,
                Subtype=pikepdf.Name.Type1,
                BaseFont=pikepdf.Name.Courier,
            )
        )
        pdf.Root.AcroForm.DR = pikepdf.Dictionary(
            Font=pikepdf.Dictionary({"/AAAAA": font})
        )
        for parent in (pdf.pages[0].Annots[0].Parent, pdf.Root.AcroForm.Fields[0]):
            parent.DA = pikepdf.String("/AAAAA 12 Tf 0 g")

    path = os.path.join(issue_pdf_directory, "PPF-2100-inline-parent.pdf")
    with open(path, "rb") as f:
        stream = edit_pdf(f.read(), add_font)
    form = PdfWrapper(stream.replace(b"/AAAAA", b"/F\xba\xdaXY"))

    output = form.read()
    assert get_font_resources(output)[form.widgets["name"].font] == "Courier"
    assert_widgets_match_output(form)


@pytest.mark.parametrize("indirect", [False, True], ids=["direct", "indirect"])
def test_ppf_2201_renaming_fonts_skips_private_data(font_form, indirect):
    # an application's private data has a /DA that names the font, which
    # isn't a default appearance of the form
    def add_private_data(pdf):
        private = pikepdf.Dictionary(DA=pikepdf.String("/#BA#DA 12 Tf 0 g"))
        if indirect:
            private = pdf.make_indirect(private)
        pdf.Root.PieceInfo = pikepdf.Dictionary(
            Vendor=pikepdf.Dictionary(Private=private)
        )

    stream = with_font_name(font_form("Regular").read(), b"/#BA#DA")
    output = PdfWrapper(edit_pdf(stream, add_private_data)).read()
    assert get_used_fonts(output) == ["Regular"]
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        private = pdf.Root.PieceInfo.Vendor.Private
        assert bytes(private.DA) == b"/#BA#DA 12 Tf 0 g"


def test_ppf_2201_renaming_fonts_keeps_own_fonts_of_annotations(font_form):
    # a free text annotation can have fonts of its own, which PDFNet looks its
    # /DA up in first: the first names one of them, and the second names a
    # font of the AcroForm and has one of its own named /F1; the field's
    # widget has a copy of the AcroForm's font, as Acrobat writes, and uses
    # the AcroForm's fonts as fields do
    def change(pdf):
        page = pdf.pages[0]
        courier = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name.Font,
                Subtype=pikepdf.Name.Type1,
                BaseFont=pikepdf.Name.Courier,
            )
        )
        for name in ("/GBK123", "/F1"):
            page.Annots.append(
                pikepdf.Dictionary(
                    Type=pikepdf.Name.Annot,
                    Subtype=pikepdf.Name.FreeText,
                    Rect=pikepdf.Array([10, 10, 90, 30]),
                    DA=pikepdf.String("/GBK123 9 Tf 0 g"),
                    DR=pikepdf.Dictionary(Font=pikepdf.Dictionary({name: courier})),
                )
            )
        font = pdf.Root.AcroForm.DR.Font.GBK123
        page.Annots[0].DR = pikepdf.Dictionary(
            Font=pikepdf.Dictionary(GBK123=pikepdf.Dictionary(font))
        )

    form = PdfWrapper(
        with_names_of_same_text(font_form("Regular", "Bold").read(), change)
    )
    output = form.read()
    # the first annotation's own font gets the new name of the AcroForm's
    # font with the same name, so each /DA still names the font it did
    assert get_own_fonts(output) == [
        (b"/F2", {b"/F2": "Courier"}),
        (b"/F2", {b"/F1": "Courier"}),
    ]
    assert get_font_resources(output)["/F2"] == "LiberationSerif-Regular"
    assert form.widgets["field_0"].font == "/F2"
    assert get_used_fonts(output)[:2] == ["Regular", "Bold"]


def test_ppf_2201_renaming_fonts_ends_at_cycles(font_form):
    # the field's parent is its own parent and lists the field as a kid
    def add_cycle(pdf):
        field = pdf.Root.AcroForm.Fields[0]
        parent = pdf.make_indirect(pikepdf.Dictionary(Kids=pikepdf.Array([field])))
        parent.Parent = parent
        field.Parent = parent

    stream = with_font_name(font_form("Regular").read(), b"/#BA#DA")
    output = PdfWrapper(edit_pdf(stream, add_cycle)).read()
    assert get_used_fonts(output) == ["Regular"]


def test_ppf_2201_keeps_font_name_in_utf_8(font_form, assert_widgets_match_output):
    # the name isn't ASCII, but it is UTF-8, which pypdf writes as it was
    stream = with_font_name(font_form("Regular").read(), b"/F\xc3\xa9abc")
    form = PdfWrapper(stream)

    output = form.read()
    assert get_font_resources(output) == {"/Féabc": "LiberationSerif-Regular"}
    assert get_used_fonts(output) == ["Regular"]
    assert_widgets_match_output(form)


def test_ppf_2201_renaming_fonts_keeps_other_resources(font_form):
    # the AcroForm has an encoding among its resources, as PPF-2100.pdf has
    def add_encoding(pdf):
        encoding = pikepdf.Dictionary(Type=pikepdf.Name.Encoding)
        pdf.Root.AcroForm.DR.Encoding = pikepdf.Dictionary(
            PDFDocEncoding=pdf.make_indirect(encoding)
        )

    stream = edit_pdf(font_form("Regular").read(), add_encoding)
    output = PdfWrapper(with_font_name(stream, b"/#BA#DA")).read()
    assert get_used_fonts(output) == ["Regular"]
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        encoding = pdf.Root.AcroForm.DR.Encoding.PDFDocEncoding
        assert encoding.Type == pikepdf.Name.Encoding


def test_ppf_2201_renaming_fonts_keeps_version(font_form):
    # the form has object streams, so qpdf, which renames the fonts, would
    # write 1.5 as its version
    stream = with_font_name(font_form("Regular").read(), b"/#BA#DA")
    with pikepdf.Pdf.open(BytesIO(stream)) as pdf, BytesIO() as f:
        pdf.save(f, object_stream_mode=pikepdf.ObjectStreamMode.generate)
        stream = f.getvalue().replace(b"%PDF-1.5", b"%PDF-1.3", 1)

    form = PdfWrapper(stream)
    assert form.version == "1.3"
    assert get_used_fonts(form.read()) == ["Regular"]


@pytest.mark.parametrize(
    ("style", "renamed"),
    [(None, b"/Missing1"), ("Italic", b"/F2")],
    ids=["missing", "own-font"],
)
def test_ppf_2206_merge_keeps_font_with_extra_operands(font_form, style, renamed):
    # the field's /DA ends with an extra "0 0", which viewers such as Poppler
    # skip; its /F1 is missing, or is its own form's Italic font
    form = font_form(style) if style else PdfWrapper(text_fields(["field_0"]))
    field = PdfWrapper(
        set_default_appearance(form.read(), "field_0", "/F1 12 Tf 0 g 0 0")
    )

    # the other form's /F1 is Bold, and each field keeps its own font
    bold = font_form("Bold")
    output = PdfArray([field, bold]).merge().pdf.read()
    assert get_used_fonts(output) == [style, "Bold"]
    assert split_default_appearances(output)[0] == (b"/F1", b"12 Tf 0 g 0 0")

    # the field comes second, so its /F1 is renamed; the rest of its /DA,
    # with the extra "0 0", stays the same
    output = PdfArray([bold, field]).merge().pdf.read()
    assert get_used_fonts(output) == ["Bold", style]
    assert split_default_appearances(output)[1] == (renamed, b"12 Tf 0 g 0 0")


def test_ppf_2206_merge_keeps_undecodable_font_with_extra_operands(font_form):
    # the fonts have names that aren't UTF-8, so opening the form renames
    # them, and each /DA ends with an extra "0 0"
    stream = with_names_of_same_text(
        font_form("Regular", "Bold").read(), add_extra_operands
    )
    output = PdfArray([PdfWrapper(stream), PdfWrapper(BlankPage())]).merge().pdf.read()
    assert get_used_fonts(output) == ["Regular", "Bold"]

    # the first font is renamed; the rest of each /DA, with the extra "0 0",
    # stays the same
    before = split_default_appearances(stream)
    after = split_default_appearances(output)
    assert after[0][0] != before[0][0]
    assert [rest for _, rest in after] == [rest for _, rest in before]
    assert all(rest.endswith(b" 0 0") for _, rest in after)


@pytest.mark.parametrize("where", ["field", "document", "note"])
def test_ppf_2207_pages_keep_font_with_extra_operands(sample_font_stream, where):
    # the form's /F1 is a font, and a /DA that ends with an extra "0 0" uses
    # it; the form is opened again, so the font isn't registered on it
    template = (
        PdfWrapper(BlankPage())
        .bulk_create_fields([Fields.TextField("a", 1, 100, 600)])
        .register_font("BoldItalic", sample_font_stream)
        .read()
    )
    form = PdfWrapper(edit_pdf(template, use_font(where, "/F1 12 Tf 0 g 0 0")))

    # the page keeps the font
    page = form.pages[0].read()
    assert get_font_resources(page) == {"/F1": "LiberationSerif-BoldItalic"}


def test_ppf_2207_pages_keep_undecodable_font_with_extra_operands(font_form):
    # the fonts have names that aren't UTF-8, so opening the form renames
    # them, and each /DA ends with an extra "0 0"
    stream = with_names_of_same_text(
        font_form("Regular", "Bold").read(), add_extra_operands
    )
    page = PdfWrapper(stream).pages[0].read()
    assert get_used_fonts(page) == ["Regular", "Bold"]

    # the first font is renamed; the rest of each /DA, with the extra "0 0",
    # stays the same
    before = split_default_appearances(stream)
    after = split_default_appearances(page)
    assert after[0][0] != before[0][0]
    assert [rest for _, rest in after] == [rest for _, rest in before]
    assert all(rest.endswith(b" 0 0") for _, rest in after)


# /DA strings where Poppler uses /F1, but PyPDFForm used to find no font or
# another one:
# - one with a "{"
# - one with a "<" whose contents aren't hex, which hide a Tf for /F2
# - one with "+" as the size
# - one where Q brings back /F1 after a Tf for /F3
ppf_2210_default_appearances = pytest.mark.parametrize(
    "default_appearance",
    [
        "/F1 12 Tf {0} 0 g",
        "/F1 12 Tf 0 g < /F2 12 Tf >",
        "/F1 + Tf {0} 0 g",
        "/F1 12 Tf q /F3 18 Tf Q 0 g",
    ],
    ids=["brace", "bad-hex", "plus-size", "restored-by-Q"],
)


@ppf_2210_default_appearances
def test_ppf_2210_register_font_skips_name_viewers_use(
    sample_font_stream, default_appearance
):
    # the field's /DA uses /F1, which the form doesn't have
    template = (
        PdfWrapper(BlankPage())
        .bulk_create_fields([Fields.TextField("a", 1, 100, 600)])
        .read()
    )
    form = PdfWrapper(edit_pdf(template, use_font("field", default_appearance)))

    # the new font gets the next name, so /F1 stays missing
    form.register_font("BoldItalic", sample_font_stream)
    assert get_font_resources(form.read()) == {"/F2": "LiberationSerif-BoldItalic"}


@ppf_2210_default_appearances
@pytest.mark.parametrize(
    ("style", "renamed"),
    [(None, b"/Missing1"), ("Italic", b"/F2")],
    ids=["missing", "own-font"],
)
def test_ppf_2210_merge_keeps_font_viewers_use(
    font_form, style, renamed, default_appearance
):
    # the field's /DA uses /F1, which is missing, or is its own form's Italic
    # font
    form = font_form(style) if style else PdfWrapper(text_fields(["field_0"]))
    field = PdfWrapper(
        set_default_appearance(form.read(), "field_0", default_appearance)
    )
    rest = default_appearance.split(" ", 1)[1].encode()

    # the other form's /F1 is Bold, and each field keeps its own font
    bold = font_form("Bold")
    output = PdfArray([field, bold]).merge().pdf.read()
    assert get_used_fonts(output) == [style, "Bold"]
    assert split_default_appearances(output)[0] == (b"/F1", rest)

    # the field comes second, so its /F1 is renamed; the rest of its /DA
    # stays the same
    output = PdfArray([bold, field]).merge().pdf.read()
    assert get_used_fonts(output) == ["Bold", style]
    assert split_default_appearances(output)[1] == (renamed, rest)


@pytest.mark.parametrize(
    ("default_appearance", "expected"),
    [
        # a broken Tf comes before the Tf that viewers use, and stays as it is
        ("7 12 Tf /F1 12 Tf {0} 0 g", b"7 12 Tf /F2 12 Tf {0} 0 g"),
        # Q brings back the first Tf, which viewers use; the second Tf has the
        # same font, so it is renamed too
        ("/F1 12 Tf q /F1 18 Tf Q 0 g", b"/F2 12 Tf q /F2 18 Tf Q 0 g"),
    ],
    ids=["broken-first-tf", "restored-by-Q"],
)
def test_ppf_2210_merge_renames_font_in_effect(font_form, default_appearance, expected):
    # the field's /DA uses its own form's Italic /F1
    field = PdfWrapper(
        set_default_appearance(
            font_form("Italic").read(), "field_0", default_appearance
        )
    )
    output = PdfArray([font_form("Bold"), field]).merge().pdf.read()

    # the Italic font is renamed /F2, and so is each readable Tf that uses it
    assert get_font_resources(output) == {
        "/F1": "LiberationSerif-Bold",
        "/F2": "LiberationSerif-Italic",
    }
    assert b" ".join(split_default_appearances(output)[1]) == expected


def test_ppf_2210_merge_keeps_font_property(font_form):
    # the field's /DA uses its own form's Italic /F1 twice; the font property
    # reads the last Tf, and viewers use the first, which Q brings back
    field = PdfWrapper(
        set_default_appearance(
            font_form("Italic").read(), "field_0", "/F1 12 Tf q /F1 18 Tf Q 0 g"
        )
    )
    merged = PdfArray([font_form("Bold"), field]).merge().pdf
    fonts = get_font_resources(merged.read())

    # the field's font is still Italic, before and after the PDF is reopened
    for pdf in (merged, PdfWrapper(merged.read())):
        assert fonts[pdf.widgets["field_0-1"].font] == "LiberationSerif-Italic"


@pytest.mark.parametrize(
    "default_appearance",
    [
        b"/F\xc3\xa0 12 Tf q /F#C3#A0 18 Tf Q 0 g",
        b"/F#C3#A0 12 Tf q /F\xc3\xa0 18 Tf Q 0 g",
    ],
    ids=["raw-first", "escaped-first"],
)
def test_ppf_2210_merge_renames_font_written_two_ways(font_form, default_appearance):
    # both forms name their font /Fà, which the PDF writes as /F#C3#A0. The
    # Italic field names it twice: once with escapes, and once with the raw
    # UTF-8 bytes, which pypdf reads in PDFDocEncoding as /FÃ€
    bold = edit_pdf(
        edit_pdf(font_form("Bold").read(), rename_font("/F1", "/Fà")),
        use_font("field", b"/F#C3#A0 12 Tf 0 g"),
    )
    italic = edit_pdf(
        edit_pdf(font_form("Italic").read(), rename_font("/F1", "/Fà")),
        use_font("field", default_appearance),
    )
    output = PdfArray([PdfWrapper(bold), PdfWrapper(italic)]).merge().pdf.read()

    # both names get the Italic font's new name, so the font property, which
    # reads the last Tf, still points to Italic
    da = b" ".join(split_default_appearances(output)[1])
    assert da == b"/F1 12 Tf q /F1 18 Tf Q 0 g"
    font = PdfWrapper(output).widgets["field_0-1"].font
    assert get_font_resources(output)[font] == "LiberationSerif-Italic"


@ppf_2210_default_appearances
def test_ppf_2210_pages_keep_font_viewers_use(sample_font_stream, default_appearance):
    # the form's /F1 is a font, and the field's /DA uses it; the form is opened
    # again, so the font isn't registered on it
    template = (
        PdfWrapper(BlankPage())
        .bulk_create_fields([Fields.TextField("a", 1, 100, 600)])
        .register_font("BoldItalic", sample_font_stream)
        .read()
    )
    form = PdfWrapper(edit_pdf(template, use_font("field", default_appearance)))

    # the page keeps the font
    page = form.pages[0].read()
    assert get_font_resources(page) == {"/F1": "LiberationSerif-BoldItalic"}


@pytest.mark.parametrize(
    ("styles", "expected", "font"),
    [
        (
            ("Italic", "BoldItalic"),
            b"/F3 12 Tf q /F4 18 Tf Q 0 g",
            "LiberationSerif-BoldItalic",
        ),
        (("Italic",), b"/F3 12 Tf q /Missing1 18 Tf Q 0 g", None),
    ],
    ids=["own-font", "missing"],
)
def test_ppf_2212_merge_keeps_font_property(font_form, styles, expected, font):
    # the field's form has /F1 Italic, and /F2 BoldItalic or no /F2. The
    # field's /DA names both: viewers use /F1, which Q brings back, and the
    # font property reads the last Tf, /F2
    field = PdfWrapper(
        set_default_appearance(
            font_form(*styles).read(), "field_0", "/F1 12 Tf q /F2 18 Tf Q 0 g"
        )
    )
    # the other form has /F1 Bold and /F2 Regular
    merged = PdfArray([font_form("Bold", "Regular"), field]).merge().pdf
    output = merged.read()
    fonts = get_font_resources(output)

    # both fonts are renamed in the /DA; viewers still use Italic
    assert b" ".join(split_default_appearances(output)[2]) == expected
    assert fonts["/F3"] == "LiberationSerif-Italic"

    # the font property still points to the field's own /F2, or to no font,
    # before and after the PDF is reopened
    for pdf in (merged, PdfWrapper(output)):
        assert fonts.get(pdf.widgets["field_0-1"].font) == font


def test_ppf_2212_register_font_skips_every_name_in_use(sample_font_stream):
    # the field's /DA names /F1 and /F2, which the form doesn't have
    template = (
        PdfWrapper(BlankPage())
        .bulk_create_fields([Fields.TextField("a", 1, 100, 600)])
        .read()
    )
    form = PdfWrapper(
        edit_pdf(template, use_font("field", "/F1 12 Tf q /F2 18 Tf Q 0 g"))
    )

    # the new font gets the next name, so /F2 stays missing
    form.register_font("BoldItalic", sample_font_stream)
    assert get_font_resources(form.read()) == {"/F3": "LiberationSerif-BoldItalic"}


def test_ppf_2212_pages_keep_every_font_named(font_samples):
    # the form's /F1 is Italic and its /F2 is BoldItalic, and the field's /DA
    # names both; the form is opened again, so the fonts aren't registered on
    # it
    pdf = PdfWrapper(BlankPage()).bulk_create_fields(
        [Fields.TextField("a", 1, 100, 600)]
    )
    for style in ("Italic", "BoldItalic"):
        pdf.register_font(
            style, os.path.join(font_samples, f"LiberationSerif-{style}.ttf")
        )
    form = PdfWrapper(
        edit_pdf(pdf.read(), use_font("field", "/F1 12 Tf q /F2 18 Tf Q 0 g"))
    )

    # the page keeps both fonts, so the font property still points to
    # BoldItalic
    page = form.pages[0]
    fonts = get_font_resources(page.read())
    assert fonts == {
        "/F1": "LiberationSerif-Italic",
        "/F2": "LiberationSerif-BoldItalic",
    }
    assert fonts[page.widgets["a"].font] == "LiberationSerif-BoldItalic"


@pytest.mark.parametrize("change", ["read", "fill"])
def test_ppf_2216_saving_keeps_resources_with_names_not_in_utf_8(change):
    # the page's text and the first field's appearance use a font whose name
    # isn't UTF-8, which pypdf changed in their resources but not in their
    # content, so a viewer drew neither
    def add_font(pdf):
        font = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name.Font,
                Subtype=pikepdf.Name.Type1,
                BaseFont=pikepdf.Name.Helvetica,
            )
        )
        page = pdf.pages[0]
        page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(Alias1=font))
        page.Contents = pdf.make_stream(b"BT /Alias1 24 Tf 50 700 Td (page text) Tj ET")
        page.Annots[0].AP = pikepdf.Dictionary(
            N=make_form(
                pdf,
                b"BT /Alias1 12 Tf 2 5 Td (field text) Tj ET",
                pikepdf.Dictionary(Font=pikepdf.Dictionary(Alias1=font)),
            )
        )

    stream = with_raw_names(text_fields(["a", "b"]), add_font, {"/Alias1": GBK_NAME})
    before = get_resource_uses(stream)
    assert before == [
        ("appearance", "/Font", GBK_NAME, True),
        ("page", "/Font", GBK_NAME, True),
    ]

    # the font gets a plain name, in the resources and the content
    form = PdfWrapper(stream)
    if change == "fill":
        form.fill({"b": "filled"})
    assert get_resource_uses(form.read()) == rename_uses(before, {GBK_NAME: b"/F1"})


@pytest.mark.parametrize(
    ("kind", "content", "new_name"),
    [
        ("/Font", b"BT /Alias1 12 Tf (text) Tj ET", b"/F1"),
        ("/XObject", b"q 10 0 0 10 0 0 cm /Alias1 Do Q", b"/X1"),
        ("/ExtGState", b"/Alias1 gs 0 0 10 10 re f", b"/GS1"),
        ("/ColorSpace", b"/Alias1 cs 0 sc 0 0 10 10 re f", b"/CS1"),
        ("/ColorSpace", b"BI /W 1 /H 1 /CS /Alias1 /BPC 8 ID \x00 EI", b"/CS1"),
        ("/Pattern", b"/Pattern cs /Alias1 scn 0 0 10 10 re f", b"/P1"),
        ("/Shading", b"/Alias1 sh", b"/Sh1"),
        ("/Properties", b"/OC /Alias1 BDC 0 0 10 10 re f EMC", b"/MC1"),
    ],
    ids=[
        "font",
        "xobject",
        "graphics-state",
        "color-space",
        "inline-image",
        "pattern",
        "shading",
        "properties",
    ],
)
def test_ppf_2216_saving_keeps_each_kind_of_resource(kind, content, new_name):
    # the page uses a resource of this kind whose name isn't UTF-8
    change = add_content("page", content, make_resource(kind))
    stream = with_raw_names(text_fields(["a"]), change, {"/Alias1": GBK_NAME})
    before = get_resource_uses(stream)
    assert ("page", kind, GBK_NAME, True) in before

    output = PdfWrapper(stream).read()
    assert get_resource_uses(output) == rename_uses(before, {GBK_NAME: new_name})


@pytest.mark.parametrize(
    "place",
    [
        "page",
        "inherited",
        "form",
        "nested-form",
        "form-without-resources",
        "widget",
        "down-state",
        "icon",
        "annotation",
        "pattern",
        "glyph",
        "soft-mask",
    ],
)
def test_ppf_2216_saving_keeps_resources_of_each_content_stream(place):
    # a content stream in this place uses a font whose name isn't UTF-8; an
    # annotation's page keeps the form's resources, whose /F1 its content
    # uses, and a viewer can look an appearance's names up in them
    annotations = ("widget", "down-state", "icon", "annotation")
    new_name = b"/F2" if place in annotations else b"/F1"
    change = add_content(
        place, b"BT /Alias1 12 Tf (text) Tj ET", make_resource("/Font")
    )
    stream = with_raw_names(text_fields(["a"]), change, {"/Alias1": GBK_NAME})
    before = get_resource_uses(stream)
    assert [each[1:] for each in before if each[2] == GBK_NAME] == [
        ("/Font", GBK_NAME, True)
    ]

    output = PdfWrapper(stream).read()
    assert get_resource_uses(output) == rename_uses(before, {GBK_NAME: new_name})


def test_ppf_2216_renaming_keeps_other_bytes():
    # the name is also in a string, a comment, a tag of marked content, a
    # dictionary, and the operand of an operator that uses no font, which
    # name no font
    content = (
        b"BT /Alias1 12 Tf (/Alias1) Tj ET % /Alias1\n"
        b"/Alias1 BMC EMC /Tag <</K /Alias1>> BDC EMC /Alias1 Do"
    )
    change = add_content("page", content, make_resource("/Font"))
    stream = with_raw_names(text_fields(["a"]), change, {"/Alias1": GBK_NAME})

    # only the font's name is renamed, and the missing image stays missing
    output = PdfWrapper(stream).read()
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        renamed = pdf.pages[0].Contents.read_bytes()
    assert renamed == content.replace(b"/Alias1", GBK_NAME).replace(
        GBK_NAME + b" 12 Tf", b"/F1 12 Tf"
    )
    assert get_resource_uses(output) == [
        ("page", "/Font", b"/F1", True),
        ("page", "/XObject", GBK_NAME, False),
    ]


def test_ppf_2216_renaming_skips_names_inside_operands():
    # the name of the property list is also in a property list that the
    # content stream writes out, where it names no resource
    content = b"/OC /Alias1 BDC EMC /OC <</MCID 0 /Alt /Alias1>> BDC EMC"
    change = add_content("page", content, make_resource("/Properties"))
    stream = with_raw_names(text_fields(["a"]), change, {"/Alias1": GBK_NAME})

    output = PdfWrapper(stream).read()
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        renamed = pdf.pages[0].Contents.read_bytes()
    assert renamed == content.replace(b"/Alias1", GBK_NAME).replace(
        b"/OC " + GBK_NAME + b" BDC", b"/OC /MC1 BDC"
    )


def test_ppf_2216_saving_keeps_resources_with_different_names_not_in_utf_8():
    # the page has two fonts whose names aren't UTF-8, which get two names
    other = b"/F\xba\xdaabd"

    def make_fonts(_pdf):
        fonts = {
            alias: pikepdf.Dictionary(
                Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=base
            )
            for alias, base in (
                ("/Alias1", pikepdf.Name.Helvetica),
                ("/Alias2", pikepdf.Name.Courier),
            )
        }
        return pikepdf.Dictionary(Font=pikepdf.Dictionary(fonts))

    content = b"BT /Alias1 12 Tf (a) Tj /Alias2 12 Tf (b) Tj ET"
    change = add_content("page", content, make_fonts)
    stream = with_raw_names(
        text_fields(["a"]), change, {"/Alias1": GBK_NAME, "/Alias2": other}
    )
    before = get_resource_uses(stream)

    output = PdfWrapper(stream).read()
    assert get_resource_uses(output) == rename_uses(
        before, {GBK_NAME: b"/F1", other: b"/F2"}
    )
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        fonts = pdf.pages[0].Resources.Font
        assert {name: str(font.BaseFont) for name, font in fonts.items()} == {
            "/F1": "/Helvetica",
            "/F2": "/Courier",
        }


@pytest.mark.parametrize("place", ["pages", "page", "form", "page-content"])
def test_ppf_2216_renaming_keeps_streams_that_content_shares(place):
    # a stream ends with the name, which the next stream uses as a font, and
    # the stream is also used elsewhere: before a stream that uses the name
    # as an image on the second page or later on the same page, or as a form
    # XObject or all of the second page's content, where the name names
    # nothing
    def change(pdf):
        first, second = pdf.pages
        shared = pdf.make_stream(b"q /Alias1")
        text = pdf.make_stream(b" 24 Tf BT 50 700 Td (text) Tj ET Q")
        image = pdf.make_stream(b" Do Q")
        resources = make_resource("/Font")(pdf)
        resources.XObject = make_resource("/XObject")(pdf).XObject
        first.Resources = resources
        # blank pages draw text in /F1
        del second.Contents
        if place == "pages":
            first.Contents = pikepdf.Array([shared, text])
            second.Resources = resources
            second.Contents = pikepdf.Array([shared, image])
        elif place == "page":
            first.Contents = pikepdf.Array([shared, text, shared, image])
        elif place == "page-content":
            first.Contents = pikepdf.Array([shared, text])
            second.Resources = resources
            second.Contents = shared
        else:
            shared.Type = pikepdf.Name.XObject
            shared.Subtype = pikepdf.Name.Form
            shared.BBox = pikepdf.Array([0, 0, 100, 100])
            resources.XObject = pikepdf.Dictionary(Fm0=shared)
            first.Contents = pikepdf.Array([shared, text, pdf.make_stream(b"/Fm0 Do")])

    stream = with_raw_names(
        PdfWrapper(BlankPage() * 2).read(), change, {"/Alias1": GBK_NAME}
    )
    before = get_resource_uses(stream)
    assert ("page", "/Font", GBK_NAME, True) in before

    # each place gets the new name of what the name is there
    output = PdfWrapper(stream).read()
    if place == "form":
        assert get_resource_uses(output) == [
            ("page", "/Font", b"/F1", True),
            ("page", "/XObject", b"/Fm0", True),
        ]
        with pikepdf.Pdf.open(BytesIO(output)) as pdf:
            form = pdf.pages[0].Resources.XObject.Fm0
            assert form.read_bytes() == b"q " + GBK_NAME
    elif place == "page-content":
        assert get_resource_uses(output) == [("page", "/Font", b"/F1", True)]
        with pikepdf.Pdf.open(BytesIO(output)) as pdf:
            assert pdf.pages[1].Contents.read_bytes() == b"q " + GBK_NAME
    else:
        assert get_resource_uses(output) == [
            ("page", "/Font", b"/F1", True),
            ("page", "/XObject", b"/X1", True),
        ]


def test_ppf_2216_renaming_avoids_fonts_of_each_page_of_shared_appearance():
    # two pages draw one appearance without resources, whose font only the
    # first page has, and the second page has /F1, which nothing uses
    def change(pdf):
        appearance = make_form(pdf, b"BT /Alias1 12 Tf (text) Tj ET")
        for page, (name, base) in zip(
            pdf.pages,
            (("/Alias1", pikepdf.Name.Helvetica), ("/F1", pikepdf.Name.Courier)),
            strict=True,
        ):
            font = pikepdf.Dictionary(
                Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=base
            )
            page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary({name: font}))
            # blank pages draw text in /F1
            del page.Contents
            page.Annots = pdf.make_indirect(
                pikepdf.Array(
                    [
                        pikepdf.Dictionary(
                            Type=pikepdf.Name.Annot,
                            Subtype=pikepdf.Name.Square,
                            Rect=pikepdf.Array([0, 0, 100, 100]),
                            AP=pikepdf.Dictionary(N=appearance),
                        )
                    ]
                )
            )

    stream = with_raw_names(
        PdfWrapper(BlankPage() * 2).read(), change, {"/Alias1": GBK_NAME}
    )

    # the second page's /F1 doesn't become the appearance's font there
    output = PdfWrapper(stream).read()
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        for page in pdf.pages:
            appearance = page.Annots[0].AP.N
            assert appearance.read_bytes() == b"BT /F2 12 Tf (text) Tj ET"
        assert [
            {name: str(font.BaseFont) for name, font in page.Resources.Font.items()}
            for page in pdf.pages
        ] == [{"/F2": "/Helvetica"}, {"/F1": "/Courier"}]


@pytest.mark.parametrize(
    "inner", ["without-resources", "with-other-resources", "missing-font"]
)
def test_ppf_2216_renaming_avoids_fonts_of_enclosing_forms(inner):
    # the page has Helvetica under a name that isn't UTF-8, and draws an outer
    # form, which draws an inner form; Poppler looks the inner form's names
    # up in its own resources, then the outer form's, and then the page's.
    # The inner form uses the page's font, and the outer form has /F1, or
    # the inner form uses /F1, which no resources have
    def change(pdf):
        def font(base):
            return pikepdf.Dictionary(
                Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=base
            )

        name = b"/F1" if inner == "missing-font" else b"/Alias1"
        inner_form = make_form(pdf, b"BT " + name + b" 24 Tf (text) Tj ET")
        if inner != "without-resources":
            inner_form.Resources = pikepdf.Dictionary(
                Font=pikepdf.Dictionary(F3=font(pikepdf.Name("/Times-Roman")))
            )
        outer = make_form(
            pdf, b"/Fm1 Do", pikepdf.Dictionary(XObject={"/Fm1": inner_form})
        )
        if inner != "missing-font":
            outer.Resources.Font = pikepdf.Dictionary(F1=font(pikepdf.Name.Courier))
        page = pdf.pages[0]
        page.Resources = pikepdf.Dictionary(
            Font=pikepdf.Dictionary(Alias1=font(pikepdf.Name.Helvetica)),
            XObject=pikepdf.Dictionary(Fm0=outer),
        )
        page.Contents = pdf.make_stream(b"/Fm0 Do")

    stream = with_raw_names(
        PdfWrapper(BlankPage()).read(), change, {"/Alias1": GBK_NAME}
    )

    # the page's font doesn't become /F1
    output = PdfWrapper(stream).read()
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        page = pdf.pages[0]
        fonts = page.Resources.Font
        assert {name: str(font.BaseFont) for name, font in fonts.items()} == {
            "/F2": "/Helvetica"
        }
        outer = page.Resources.XObject.Fm0
        name = b"/F1" if inner == "missing-font" else b"/F2"
        assert outer.Resources.XObject.Fm1.read_bytes() == (
            b"BT " + name + b" 24 Tf (text) Tj ET"
        )


def test_ppf_2216_renaming_finds_operands_in_other_streams():
    # the page's content is two streams: the first ends with the font's name,
    # and the second starts with the rest of the operation
    def change(pdf):
        add_content("page", b"", make_resource("/Font"))(pdf)
        pdf.pages[0].Contents = pikepdf.Array(
            [pdf.make_stream(b"BT /Alias1"), pdf.make_stream(b"12 Tf (a) Tj ET")]
        )

    stream = with_raw_names(text_fields(["a"]), change, {"/Alias1": GBK_NAME})
    output = PdfWrapper(stream).read()
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        contents = [each.read_bytes() for each in pdf.pages[0].Contents]
    assert contents == [b"BT /F1", b"12 Tf (a) Tj ET"]
    assert get_resource_uses(output) == [("page", "/Font", b"/F1", True)]


def test_ppf_2216_renaming_skips_names_in_use():
    # the page also uses /F1, which isn't one of its fonts, so a viewer draws
    # that text in a fallback font
    content = b"BT /F1 12 Tf (a) Tj /Alias1 12 Tf (b) Tj ET"
    change = add_content("page", content, make_resource("/Font"))
    stream = with_raw_names(text_fields(["a"]), change, {"/Alias1": GBK_NAME})

    # the font gets the next name, so /F1 stays missing
    assert get_resource_uses(PdfWrapper(stream).read()) == [
        ("page", "/Font", b"/F1", False),
        ("page", "/Font", b"/F2", True),
    ]


def test_ppf_2216_saving_keeps_resources_with_names_of_same_text():
    # pypdf reads the names of the page's two fonts as the same text, so the
    # PDF it wrote kept only one of them
    def add_fonts(pdf):
        fonts = {
            name: pikepdf.Dictionary(
                Type=pikepdf.Name.Font,
                Subtype=pikepdf.Name.Type1,
                BaseFont=pikepdf.Name(base_font),
            )
            for name, base_font in (("/Q1", "/Helvetica"), ("/Q22", "/Courier"))
        }
        page = pdf.pages[0]
        page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(fonts))
        page.Contents = pdf.make_stream(b"BT /Q1 12 Tf (a) Tj /Q22 12 Tf (b) Tj ET")

    utf_8 = b"/\xe9\xbb\x91"
    stream = with_raw_names(
        text_fields(["a"]), add_fonts, {"/Q1": b"/\xba\xda", "/Q22": utf_8}
    )

    # the font whose name isn't UTF-8 gets a plain name, and both are kept
    output = PdfWrapper(stream).read()
    assert get_resource_uses(output) == [
        ("page", "/Font", b"/F1", True),
        ("page", "/Font", utf_8, True),
    ]
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        fonts = pdf.pages[0].Resources.Font
        assert {
            get_name_bytes(name): str(font.BaseFont) for name, font in fonts.items()
        } == {
            b"/F1": "/Helvetica",
            utf_8: "/Courier",
        }


def test_ppf_2216_appearances_keep_fonts_of_form(assert_widgets_match_output):
    # the form's font has a name that isn't UTF-8, which the fields' /DA use,
    # and so do the first field's appearance, whose resources have the same
    # font, and the second field's, which has no resources, so Acrobat looks
    # its names up in the form's fonts
    def add_font(pdf):
        font = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name.Font,
                Subtype=pikepdf.Name.Type1,
                BaseFont=pikepdf.Name.Helvetica,
            )
        )
        pdf.Root.AcroForm.DR = pikepdf.Dictionary(Font=pikepdf.Dictionary(Alias1=font))
        first, second = pdf.pages[0].Annots
        first.AP = pikepdf.Dictionary(
            N=make_form(
                pdf,
                b"BT /Alias1 12 Tf (a) Tj ET",
                pikepdf.Dictionary(Font=pikepdf.Dictionary(Alias1=font)),
            )
        )
        second.AP = pikepdf.Dictionary(N=make_form(pdf, b"BT /Alias1 12 Tf (b) Tj ET"))
        for annot in (first, second):
            annot.DA = pikepdf.String("/Alias1 12 Tf 0 g")

    stream = with_raw_names(text_fields(["a", "b"]), add_font, {"/Alias1": GBK_NAME})
    before = get_resource_uses(stream)
    assert ("page", "/Font", b"/F1", True) in before

    # every one of them gets the same name, which isn't /F1, a font of the
    # page, which Poppler looks the second appearance's names up in
    form = PdfWrapper(stream)
    output = form.read()
    assert get_font_resources(output) == {"/F2": "Helvetica"}
    assert [form.widgets[key].font for key in ("a", "b")] == ["/F2", "/F2"]
    assert get_resource_uses(output) == rename_uses(before, {GBK_NAME: b"/F2"})
    assert_widgets_match_output(form)


def test_ppf_2216_keeps_resource_names_in_utf_8():
    # the name isn't ASCII, but it is UTF-8, which pypdf writes as it was
    name = b"/F\xc3\xa9abc"
    change = add_content(
        "page", b"BT /Alias1 12 Tf (text) Tj ET", make_resource("/Font")
    )
    stream = with_raw_names(text_fields(["a"]), change, {"/Alias1": name})

    output = PdfWrapper(stream).read()
    assert get_resource_uses(output) == [("page", "/Font", name, True)]


def test_ppf_2216_renaming_skips_content_it_cannot_read():
    # the page's content has a filter that qpdf can't decode, and the field's
    # appearance uses a font whose name isn't UTF-8; the page has /F1
    def change(pdf):
        add_content("widget", b"BT /Alias1 12 Tf (text) Tj ET", make_resource("/Font"))(
            pdf
        )
        pdf.pages[0].Contents = pdf.make_stream(
            b"unreadable", Filter=pikepdf.Name("/Unknown")
        )

    stream = with_raw_names(text_fields(["a"]), change, {"/Alias1": GBK_NAME})

    # the page's content is kept as it is
    output = PdfWrapper(stream).read()
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        page = pdf.pages[0]
        assert page.Contents.read_raw_bytes() == b"unreadable"
        appearance = page.Annots[0].AP.N
        assert list(appearance.Resources.Font.keys()) == ["/F2"]
        assert appearance.read_bytes() == b"BT /F2 12 Tf (text) Tj ET"


def _read_data(stream):
    # the data of a stream, decoded unless its filter is unknown
    if stream.get("/Filter") == pikepdf.Name("/Unknown"):
        return stream.read_raw_bytes()
    return stream.read_bytes()


@pytest.mark.parametrize(
    ("place", "unread"),
    [
        (
            "page",
            lambda pdf: pdf.make_stream(
                b"BI /W 9 /H 1 /CS /G /BPC 8 ID ab EI /Alias1 12 Tf EI"
            ),
        ),
        (
            "page",
            lambda pdf: pikepdf.Array(
                [
                    pdf.make_stream(b"BI /W 9 /H 1 /CS /G /BPC 8 ID"),
                    pdf.make_stream(b"ab /Alias1 12 Tf EI"),
                ]
            ),
        ),
        (
            "appearance",
            lambda pdf: pdf.make_stream(b"unreadable", Filter=pikepdf.Name("/Unknown")),
        ),
    ],
    ids=["page-image", "page-image-without-end", "appearance-filter"],
)
def test_ppf_2216_renaming_keeps_names_that_unread_content_can_use(place, unread):
    # the first page's content or its annotation's appearance can't be read
    # for sure: qpdf can't decode it, or can't be sure where the data of an
    # inline image ends, whose 9 samples a viewer reads before it looks for
    # EI; the first page has /Alias1, and the appearance has /Alias3, and
    # the second page uses /Alias1 and /Alias2; no name is UTF-8
    names = {
        "/Alias1": GBK_NAME,
        "/Alias2": b"/F\xba\xdbabc",
        "/Alias3": b"/F\xba\xdcabc",
    }

    def change(pdf):
        first, second = pdf.pages
        font = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name.Font,
                Subtype=pikepdf.Name.Type1,
                BaseFont=pikepdf.Name.Helvetica,
            )
        )
        content = {
            "page": pdf.make_stream(b"BT /Alias1 12 Tf (a) Tj ET"),
            "appearance": pdf.make_stream(b"BT /Alias3 12 Tf (c) Tj ET"),
        }
        content[place] = unread(pdf)
        appearance = content["appearance"]
        appearance.Type = pikepdf.Name.XObject
        appearance.Subtype = pikepdf.Name.Form
        appearance.BBox = pikepdf.Array([0, 0, 100, 100])
        appearance.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(Alias3=font))
        first.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(Alias1=font))
        first.Contents = content["page"]
        first.Annots = pikepdf.Array(
            [
                pdf.make_indirect(
                    pikepdf.Dictionary(
                        Type=pikepdf.Name.Annot,
                        Subtype=pikepdf.Name.Square,
                        Rect=pikepdf.Array([0, 0, 100, 100]),
                        AP=pikepdf.Dictionary(N=appearance),
                    )
                )
            ]
        )
        second.Resources = pikepdf.Dictionary(
            Font=pikepdf.Dictionary(Alias1=font, Alias2=font)
        )
        second.Contents = pdf.make_stream(
            b"BT /Alias1 12 Tf (a) Tj /Alias2 12 Tf (b) Tj ET"
        )

    def read_first_page(stream):
        # the data of each stream of the first page's content, and of its
        # appearance
        with pikepdf.Pdf.open(BytesIO(stream)) as pdf:
            page = pdf.pages[0]
            contents = page.Contents
            streams = contents if isinstance(contents, pikepdf.Array) else [contents]
            return [_read_data(each) for each in streams], _read_data(
                page.Annots[0].AP.N
            )

    stream = with_raw_names(PdfWrapper(BlankPage() * 2).read(), change, names)
    page_before, appearance_before = read_first_page(stream)

    # what can't be read is kept, and so are the names that it can use: a
    # page's content uses the page's resources, and an appearance can use
    # those of each content stream on the page; the second page keeps
    # /Alias1, and the other names are renamed, /Alias3 first
    output = PdfWrapper(stream).read()
    page_after, appearance_after = read_first_page(output)
    if place == "page":
        assert page_after == page_before
        assert appearance_after == b"BT /F1 12 Tf (c) Tj ET"
        new_name = b"/F2"
    else:
        assert page_after == [b"BT " + GBK_NAME + b" 12 Tf (a) Tj ET"]
        assert appearance_after == appearance_before
        new_name = b"/F1"
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        second = pdf.pages[1]
        assert second.Contents.read_bytes() == (
            b"BT " + GBK_NAME + b" 12 Tf (a) Tj " + new_name + b" 12 Tf (b) Tj ET"
        )
        assert new_name.decode() in second.Resources.Font


def test_ppf_2216_renaming_form_fonts_keeps_names_that_unread_content_can_use():
    # the form's font has a name that isn't UTF-8, which the field's /DA and
    # appearance use, and the page has it too; qpdf can't decode the page's
    # content, which can use it
    def change(pdf):
        font = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name.Font,
                Subtype=pikepdf.Name.Type1,
                BaseFont=pikepdf.Name.Helvetica,
            )
        )
        pdf.Root.AcroForm.DR = pikepdf.Dictionary(Font=pikepdf.Dictionary(Alias1=font))
        page = pdf.pages[0]
        page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(Alias1=font))
        page.Contents = pdf.make_stream(b"unreadable", Filter=pikepdf.Name("/Unknown"))
        widget = page.Annots[0]
        widget.AP = pikepdf.Dictionary(
            N=make_form(
                pdf,
                b"BT /Alias1 12 Tf (a) Tj ET",
                pikepdf.Dictionary(Font=pikepdf.Dictionary(Alias1=font)),
            )
        )
        widget.DA = pikepdf.String("/Alias1 12 Tf 0 g")

    stream = with_raw_names(text_fields(["a"]), change, {"/Alias1": GBK_NAME})

    # the form's font and the field's /DA are renamed, as on master, and the
    # appearance keeps the name, as the page does
    form = PdfWrapper(stream)
    output = form.read()
    assert form.widgets["a"].font == "/F1"
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        assert list(pdf.Root.AcroForm.DR.Font.keys()) == ["/F1"]
        appearance = pdf.pages[0].Annots[0].AP.N
        assert appearance.read_bytes() == b"BT " + GBK_NAME + b" 12 Tf (a) Tj ET"


# an inline image that qpdf can't be sure where it ends, since it doesn't
# decode DCT
DCT_IMAGE = b"BI /W 1 /H 1 /CS /G /BPC 8 /F /DCT ID \xff\xd8\xff\xd9 EI"
# the 52 samples of an inline image, which have EI, and then a color space's
# name that isn't UTF-8, in cs; qpdf ends the image's data at that EI, and a
# viewer reads all 52 samples before it looks for EI
FALSE_EI_SAMPLES = b"abc EI /F#BA#DAabc cs 0 g 0 0 m 1 1 l S abcdefghi012"


def test_ppf_2216_renaming_keeps_unread_content_of_other_pages():
    # the first page draws only an inline image, whose 52 samples have EI,
    # and then a color space's name that isn't UTF-8, in cs; the second page
    # has the color space and uses it
    image = b"BI /W 52 /H 1 /CS /G /BPC 8 ID " + FALSE_EI_SAMPLES + b" EI"

    def change(pdf):
        first, second = pdf.pages
        first.Contents = pdf.make_stream(image)
        second.Resources = make_resource("/ColorSpace")(pdf)
        second.Contents = pdf.make_stream(b"/Alias1 cs 0 sc 0 0 10 10 re f")

    stream = with_raw_names(
        PdfWrapper(BlankPage() * 2).read(), change, {"/Alias1": GBK_NAME}
    )

    # the second page's color space is renamed, and the first page keeps all
    # 52 samples
    output = PdfWrapper(stream).read()
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        first, second = pdf.pages
        assert first.Contents.read_bytes() == image
        assert second.Contents.read_bytes() == b"/CS1 cs 0 sc 0 0 10 10 re f"


@pytest.mark.parametrize("place", ["page", "form"])
def test_ppf_2216_renaming_keeps_streams_that_unread_content_shares(place):
    # the first page's content has an inline image that qpdf can't be sure
    # where it ends, and a stream that is also used elsewhere: on the second
    # page, where it ends with the name of an image, and on the first page
    # with the name of a font, or drawn as a form XObject on the second page,
    # which uses its own font
    def change(pdf):
        first, second = pdf.pages
        if place == "page":
            shared = pdf.make_stream(b"q /Alias1")
            first.Resources = make_resource("/Font")(pdf)
            first.Contents = pikepdf.Array(
                [shared, pdf.make_stream(b" 24 Tf BT (text) Tj ET Q " + DCT_IMAGE)]
            )
            second.Resources = make_resource("/XObject")(pdf)
            second.Contents = pikepdf.Array([shared, pdf.make_stream(b" Do Q")])
        else:
            shared = make_form(
                pdf, b"BT /Alias1 12 Tf (text) Tj ET", make_resource("/Font")(pdf)
            )
            first.Contents = pikepdf.Array([shared, pdf.make_stream(DCT_IMAGE)])
            second.Resources = pikepdf.Dictionary(
                XObject=pikepdf.Dictionary(Fm0=shared)
            )
            second.Contents = pdf.make_stream(b"/Fm0 Do")

    stream = with_raw_names(
        PdfWrapper(BlankPage() * 2).read(), change, {"/Alias1": GBK_NAME}
    )

    # the first page keeps its bytes, and the name is renamed elsewhere
    output = PdfWrapper(stream).read()
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        first, second = pdf.pages
        data = [each.read_bytes() for each in first.Contents]
        if place == "page":
            assert data == [
                b"q " + GBK_NAME,
                b" 24 Tf BT (text) Tj ET Q " + DCT_IMAGE,
            ]
            assert [each.read_bytes() for each in second.Contents] == [
                b"q /X1",
                b" Do Q",
            ]
        else:
            assert data == [b"BT " + GBK_NAME + b" 12 Tf (text) Tj ET", DCT_IMAGE]
            form = second.Resources.XObject.Fm0
            assert form.read_bytes() == b"BT /F1 12 Tf (text) Tj ET"


def test_ppf_2216_renaming_keeps_content_that_is_unread_on_another_page():
    # both pages draw one content stream, which uses a color space whose name
    # isn't UTF-8, that only the second page has, and draws an inline image
    # in /CS0, which is RGB on the first page, where its data is too short,
    # and gray on the second
    content = b"/Alias1 cs 0 sc 0 0 10 10 re f BI /W 1 /H 1 /CS /CS0 /BPC 8 ID \x00 EI"

    def change(pdf):
        first, second = pdf.pages
        shared = pdf.make_stream(content)
        first.Resources = pikepdf.Dictionary(
            ColorSpace=pikepdf.Dictionary(CS0=pikepdf.Name.DeviceRGB)
        )
        second.Resources = make_resource("/ColorSpace")(pdf)
        second.Resources.ColorSpace.CS0 = pikepdf.Name.DeviceGray
        first.Contents = shared
        second.Contents = shared

    stream = with_raw_names(
        PdfWrapper(BlankPage() * 2).read(), change, {"/Alias1": GBK_NAME}
    )

    # the content stream can't be changed on the second page alone, so the
    # second page keeps the name too
    output = PdfWrapper(stream).read()
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        first, second = pdf.pages
        for page in (first, second):
            assert page.Contents.read_bytes() == content.replace(b"/Alias1", GBK_NAME)
        assert "/CS1" not in second.Resources.ColorSpace


def test_ppf_2216_renaming_keeps_samples_of_inline_images():
    # an inline image's 52 samples have EI, and then the name of the page's
    # color space, in cs, which isn't UTF-8; qpdf ends the image's data at
    # that EI, and a viewer reads all 52 samples before it looks for EI
    assert len(FALSE_EI_SAMPLES) == 52
    content = (
        b"/Alias1 cs 0 sc 0 0 10 10 re f BI /W 52 /H 1 /CS /G /BPC 8 ID "
        + FALSE_EI_SAMPLES
        + b" EI"
    )
    change = add_content("page", content, make_resource("/ColorSpace"))
    stream = with_raw_names(text_fields(["a"]), change, {"/Alias1": GBK_NAME})

    # qpdf can't be sure where the image ends, so the page keeps its names,
    # and all 52 samples
    output = PdfWrapper(stream).read()
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        assert pdf.pages[0].Contents.read_bytes() == content.replace(
            b"/Alias1", GBK_NAME
        )


def test_ppf_2216_renaming_inline_images_keeps_names_of_no_resource():
    # the page uses its color space in cs, as the base of an inline image's
    # indexed color space, and as the colorant of a separation color space
    # that is the base of another one, where the name names no resource
    separation = (
        b"[/Separation /Alias1 /DeviceGray"
        b" <</FunctionType 2 /Domain [0 1] /C0 [1] /C1 [0] /N 1>>]"
    )
    content = (
        b"/Alias1 cs 0 sc 0 0 10 10 re f"
        b" BI /W 1 /H 1 /CS [/I /Alias1 0 <00>] /BPC 8 ID \x00 EI"
        b" BI /W 1 /H 1 /CS [/I " + separation + b" 0 <00>] /BPC 8 ID \x00 EI"
    )
    change = add_content("page", content, make_resource("/ColorSpace"))
    stream = with_raw_names(text_fields(["a"]), change, {"/Alias1": GBK_NAME})

    output = PdfWrapper(stream).read()
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        assert pdf.pages[0].Contents.read_bytes() == content.replace(
            b"/Alias1 cs", b"/CS1 cs"
        ).replace(b"[/I /Alias1", b"[/I /CS1").replace(b"/Alias1", GBK_NAME)


def _make_icc_based(count):
    # a function that makes an ICC based color space whose /N is "count", or
    # without /N for None
    def make(pdf):
        profile = pdf.make_stream(b"")
        if count is not None:
            profile.N = count
        return pikepdf.Array([pikepdf.Name.ICCBased, profile])

    return make


FLATE_DATA = zlib.compress(b"\x00")


@pytest.mark.parametrize(
    ("image", "spaces", "renamed"),
    [
        (b"/W 2 /H 1 /CS /G /BPC 8 ID \x00\x00", {}, True),
        (
            (
                b"/Width 1 /Height 1 /ColorSpace /DeviceRGB /BitsPerComponent 8"
                b" ID \x00\x00\x00"
            ),
            {},
            True,
        ),
        (b"/IM true /W 16 /H 2 ID \x00\x00\x00\x00", {}, True),
        (b"/W 2 /H 1 /CS [/I /RGB 1 <000000ffffff>] /BPC 8 ID \x00\x01", {}, True),
        (b"/W 2 /H 1 /CS /Alias1 /BPC 8 ID \x00\x00", {}, True),
        (
            b"/W 1 /H 1 /CS /CS0 /BPC 8 ID \x00\x00\x00",
            {"/CS0": _make_icc_based(3)},
            True,
        ),
        (
            b"/W 1 /H 1 /CS /CS0 /BPC 8 ID \x00\x00",
            {
                "/CS0": lambda _pdf: pikepdf.Array(
                    [
                        pikepdf.Name.DeviceN,
                        pikepdf.Array([pikepdf.Name.A, pikepdf.Name.B]),
                        pikepdf.Name.DeviceGray,
                        pikepdf.Dictionary(FunctionType=2, Domain=[0, 1], N=1),
                    ]
                )
            },
            True,
        ),
        (
            b"/W 1 /H 1 /CS /RGB /BPC 8 ID \x00\x00\x00\x00",
            {"/DefaultRGB": lambda _pdf: pikepdf.Name.DeviceCMYK},
            True,
        ),
        (b"/W 1 /H 1 /CS /G /BPC 8 /F /AHx ID 00>", {}, True),
        (
            b"/W 1 /H 1 /CS /G /BPC 8 /F [/A85 /Fl] ID "
            + base64.a85encode(FLATE_DATA)
            + b"~>",
            {},
            True,
        ),
        (b"/W 1 /H 1 /CS /G /BPC 8 /Filter /FlateDecode ID " + FLATE_DATA, {}, True),
        (b"/L 1 /W 1 /H 1 /CS /G /BPC 8 ID \x00", {}, True),
        (b"/W 6 /H 1 /CS /G /BPC 8 ID xxEIxx", {}, False),
        (b"/W 4 /H 1 /CS /G /BPC 8 ID \x00", {}, False),
        (b"/IM true /W 16 /H 2 ID \x00\x00", {}, False),
        (b"/W 3 /H 1 /CS [/I /RGB 1 <000000ffffff>] /BPC 8 ID \x00", {}, False),
        (b"/L 9 /W 1 /H 1 /CS /G /BPC 8 ID \x00", {}, False),
        (b"/W 1 /H 1 /CS /G /BPC 8 /F /DCT ID \xff\xd8", {}, False),
        (b"/W 1 /H 1 /CS /G /BPC 8 /F [] ID \x00", {}, False),
        (b"/W 1 /H 1 /CS /G /BPC 8 /F /AHx ID 00", {}, False),
        (b"/W 1 /H 1 /CS /G /BPC 8 /F /A85 ID !!", {}, False),
        (b"/W 1 /H 1 /CS /G /BPC 8 /F /Fl ID \x00\x01", {}, False),
        (b"/W 1 /H 1 /CS /G /BPC 8 /F /Fl ID " + FLATE_DATA[:-6], {}, False),
        (b"/H 1 /CS /G /BPC 8 ID \x00", {}, False),
        (b"/W 0 /H 1 /CS /G /BPC 8 ID \x00", {}, False),
        (b"/W 1 /Width 1 /H 1 /CS /G /BPC 8 ID \x00", {}, False),
        (b"/W 1 /H 1 /CS /G /BPC 8 1 2 ID \x00", {}, False),
        (b"/W 1 /H 1 /CS /G /BPC 8 /I ID \x00", {}, False),
        (b"/W 1 /H 1 /CS /G /BPC 8 /D [ID \x00", {}, False),
        (b"/W 1 /H 1 /BPC 8 ID \x00", {}, False),
        (b"/W 1 /H 1 /CS [/CalGray <<>>] /BPC 8 ID \x00", {}, False),
        (b"/W 1 /H 1 /CS /CS9 /BPC 8 ID \x00", {}, False),
        (
            b"/W 1 /H 1 /CS /CS0 /BPC 8 ID \x00",
            {"/CS0": lambda _pdf: pikepdf.Name.Pattern},
            False,
        ),
        (
            b"/W 1 /H 1 /CS /CS0 /BPC 8 ID \x00\x00\x00",
            {"/CS0": _make_icc_based(None)},
            False,
        ),
        (
            b"/W 1 /H 1 /CS /G /BPC 8 ID \x00",
            {"/G": lambda _pdf: pikepdf.Name.DeviceRGB},
            False,
        ),
        (
            b"/W 1 /H 1 /CS /G /BPC 8 ID \x00",
            {"/DefaultGray": lambda _pdf: pikepdf.Name.DeviceRGB},
            False,
        ),
    ],
    ids=[
        "device-gray",
        "full-keys",
        "image-mask",
        "indexed",
        "resource",
        "icc-based",
        "device-n",
        "default-color-space",
        "hex",
        "a85-and-flate",
        "flate",
        "length",
        "samples-with-ei",
        "too-short",
        "image-mask-too-short",
        "indexed-too-short",
        "longer-length",
        "unsupported-filter",
        "no-filter",
        "hex-without-end",
        "a85-without-end",
        "flate-not-zlib",
        "flate-without-end",
        "no-width",
        "zero-width",
        "key-twice",
        "key-not-name",
        "key-without-value",
        "data-in-array",
        "no-color-space",
        "color-space-array",
        "missing-resource",
        "uncounted-resource",
        "icc-based-without-count",
        "device-name-of-resource",
        "default-color-space-too-short",
    ],
)
def test_ppf_2216_renaming_checks_where_inline_images_end(image, spaces, renamed):
    # the page uses its color space, whose name isn't UTF-8, and draws an
    # inline image after it, which can use the page's other color spaces; a
    # viewer such as Poppler reads as many bytes as the image needs and then
    # looks for EI, so the names on the page are renamed only if qpdf's data
    # of the image has all of them and no other EI
    content = b"/Alias1 cs 0 sc 0 0 10 10 re f BI " + image + b" EI"

    def make_resources(pdf):
        resources = make_resource("/ColorSpace")(pdf)
        for name, make in spaces.items():
            resources.ColorSpace[name] = make(pdf)
        return resources

    change = add_content("page", content, make_resources)
    stream = with_raw_names(text_fields(["a"]), change, {"/Alias1": GBK_NAME})

    output = PdfWrapper(stream).read()
    with pikepdf.Pdf.open(BytesIO(output)) as pdf:
        assert pdf.pages[0].Contents.read_bytes() == content.replace(
            b"/Alias1", b"/CS1" if renamed else GBK_NAME
        )


def test_ppf_2216_drawing_keeps_resources_of_pdf_without_fields():
    # the PDF has no fields, and the appearance of an annotation uses a font
    # whose name isn't UTF-8; drawing writes the PDF with pypdf, and the page
    # has /F1
    change = add_content(
        "annotation", b"BT /Alias1 12 Tf (text) Tj ET", make_resource("/Font")
    )
    stream = with_raw_names(
        PdfWrapper(BlankPage()).read(), change, {"/Alias1": GBK_NAME}
    )

    form = PdfWrapper(stream).draw([RawElements.RawText("drawn", 1, 100, 100)])
    uses = get_resource_uses(form.read())
    assert [each for each in uses if each[0] == "appearance"] == [
        ("appearance", "/Font", b"/F2", True)
    ]


@pytest.mark.parametrize("revision", [4, 6])
def test_ppf_2216_renaming_keeps_encryption(revision):
    # the PDF has no fields, opens without a password, and doesn't allow
    # printing or copying text; its page uses a font whose name isn't UTF-8,
    # which gets /F1 in a PDF that is encrypted as the input is
    change = add_content(
        "page", b"BT /Alias1 24 Tf 50 700 Td (text) Tj ET", make_resource("/Font")
    )
    stream = with_raw_names(
        PdfWrapper(BlankPage()).read(), change, {"/Alias1": GBK_NAME}
    )
    with pikepdf.Pdf.open(BytesIO(stream)) as pdf, BytesIO() as f:
        pdf.save(
            f,
            encryption=pikepdf.Encryption(
                owner="owner",
                user="",
                R=revision,
                allow=pikepdf.Permissions(
                    extract=False, print_lowres=False, print_highres=False
                ),
            ),
        )
        stream = f.getvalue()

    output = PdfWrapper(stream).read()
    assert get_resource_uses(output) == [("page", "/Font", b"/F1", True)]
    with (
        pikepdf.Pdf.open(BytesIO(stream)) as before,
        pikepdf.Pdf.open(BytesIO(output)) as after,
    ):
        assert after.is_encrypted
        assert revision == after.encryption.R
        assert after.allow == before.allow
        assert not after.allow.print_highres
        assert not after.allow.extract


@pytest.mark.parametrize(
    ("names", "expected"),
    [({"/Alias1": GBK_NAME}, b"/F1"), ({}, b"/Alias1")],
    ids=["not-utf-8", "ascii"],
)
def test_ppf_2216_renaming_ends_at_cycles(names, expected):
    # the form XObject that the page draws has itself among its resources;
    # when every name is ASCII, the check for names to rename goes around
    # the whole cycle
    def change(pdf):
        add_content("form", b"BT /Alias1 12 Tf (text) Tj ET", make_resource("/Font"))(
            pdf
        )
        form = pdf.pages[0].Resources.XObject.Fm0
        form.Resources.XObject = pikepdf.Dictionary(Fm0=form)

    stream = with_raw_names(text_fields(["a"]), change, names)

    output = PdfWrapper(stream).read()
    assert ("form", "/Font", expected, True) in get_resource_uses(output)


@pytest.mark.parametrize(
    "name",
    [b"/#BA#DA", GBK_NAME, b"/Caf\xe9ab"],
    ids=["gbk-escaped", "gbk", "latin-1"],
)
def test_ppf_2218_saving_keeps_own_font_of_annotation(
    name, assert_widgets_match_output
):
    # a free text annotation's /DA names a font in its own /DR, whose name
    # isn't UTF-8; pypdf wrote the name in UTF-8 in the /DR but not in the
    # /DA, which then named no font
    stream = with_raw_names(
        text_fields(["a"]),
        add_free_text("/Alias1 12 Tf 0 g", {"/Alias1": "Courier"}),
        {"/Alias1": name},
    )
    form = PdfWrapper(stream)

    # the font gets a plain name in both, and the AcroForm stays as it was
    output = form.read()
    assert get_own_fonts(output) == [(b"/F1", {b"/F1": "Courier"})]
    assert get_font_resources(output) == get_font_resources(stream)
    assert_widgets_match_output(form)


@pytest.mark.parametrize(
    "default_appearance",
    ["/Alias1 12 Tf 0 g", None],
    ids=["named", "not-named"],
)
def test_ppf_2218_saving_keeps_own_fonts_with_names_of_same_text(default_appearance):
    # pypdf reads the names of the annotation's two fonts as the same text, so
    # the PDF it wrote kept only one of them, also when its /DA names neither
    stream = with_raw_names(
        text_fields(["a"]),
        add_free_text(
            default_appearance, {"/Alias1": "Courier", "/Alias2xyz": "Times-Roman"}
        ),
        {"/Alias1": b"/#BA#DA", "/Alias2xyz": b"/#E9#BB#91"},
    )

    # only the name that isn't UTF-8 changes
    output = PdfWrapper(stream).read()
    named = b"/F1" if default_appearance else None
    assert get_own_fonts(output) == [
        (named, {b"/F1": "Courier", b"/\xe9\xbb\x91": "Times-Roman"})
    ]


def test_ppf_2218_renaming_keeps_own_fonts_that_annotations_share():
    # two free text annotations share one /DR, whose font name isn't UTF-8
    stream = with_raw_names(
        text_fields(["a"]),
        add_free_text("/Alias1 12 Tf 0 g", {"/Alias1": "Courier"}, count=2),
        {"/Alias1": GBK_NAME},
    )

    # each gets a copy with the new name
    output = PdfWrapper(stream).read()
    assert get_own_fonts(output) == [(b"/F1", {b"/F1": "Courier"})] * 2


def test_ppf_2218_renaming_only_own_fonts_skips_content(monkeypatch):
    # only the annotation's own font needs a new name, which content streams
    # don't use, so they aren't read
    error = AssertionError("content streams were read")

    def fail(*_args):
        raise error

    CacheControl.clear()
    monkeypatch.setattr(ContentNames, "read", fail)
    stream = with_raw_names(
        text_fields(["a"]),
        add_free_text("/Alias1 12 Tf 0 g", {"/Alias1": "Courier"}),
        {"/Alias1": GBK_NAME},
    )

    output = PdfWrapper(stream).read()
    assert get_own_fonts(output) == [(b"/F1", {b"/F1": "Courier"})]


@pytest.mark.parametrize(
    ("order", "own_fonts", "form_fonts"),
    [
        (
            "renamed-first",
            [(b"/F1", {b"/F1": "Courier"}), (b"/F2", {b"/F2": "Times-Roman"})],
            {"/F2": "LiberationSerif-Regular"},
        ),
        (
            "renamed-last",
            [
                (b"/F1", {b"/F1": "Times-Roman"}),
                (b"/Missing1", {b"/Missing1": "Courier"}),
            ],
            {"/F1": "LiberationSerif-Regular"},
        ),
    ],
    ids=["renamed-first", "renamed-last"],
)
def test_ppf_2218_merge_keeps_own_fonts_of_annotations(
    font_form, order, own_fonts, form_fonts
):
    # the first PDF's annotation has a font of its own whose name isn't UTF-8,
    # which becomes /F1; the second PDF's AcroForm has a font /F1, and its
    # annotation has another font /F1 of its own; merging renamed an /F1 in
    # the annotation's /DA, but not in its /DR, so the /DA named no font of
    # its own
    renamed = PdfWrapper(
        with_raw_names(
            text_fields(["a"]),
            add_free_text("/Alias1 12 Tf 0 g", {"/Alias1": "Courier"}),
            {"/Alias1": GBK_NAME},
        )
    )
    other = PdfWrapper(
        edit_pdf(
            font_form("Regular").read(),
            add_free_text("/F1 12 Tf 0 g", {"/F1": "Times-Roman"}),
        )
    )
    forms = [renamed, other] if order == "renamed-first" else [other, renamed]

    # each annotation's own font gets the new name too; the AcroForm's fonts
    # keep what each name was, so a viewer that only uses them sees no change
    output = PdfArray(forms).merge().pdf.read()
    assert get_own_fonts(output) == own_fonts
    assert get_font_resources(output) == form_fonts


@pytest.mark.parametrize(
    ("revision", "aes"),
    [(2, False), (3, False), (4, False), (4, True), (6, True)],
    ids=["rc4-40", "rc4-128", "rc4-128-revision-4", "aes-128", "aes-256"],
)
@pytest.mark.parametrize(
    ("fields", "operation"),
    [
        (["a"], PdfWrapper),
        (["a"], lambda stream: PdfWrapper(stream).fill({"a": "x"})),
        (["a"], lambda stream: PdfWrapper(stream, title="title")),
        ([], PdfWrapper),
        (
            [],
            lambda stream: PdfWrapper(stream).draw(
                [RawElements.RawText("drawn", 1, 100, 100)]
            ),
        ),
        (
            [],
            lambda stream: PdfWrapper(stream).bulk_create_fields(
                [Fields.TextField("b", 1, 100, 100)]
            ),
        ),
        ([], lambda stream: PdfWrapper(stream).change_version("2.0")),
    ],
    ids=[
        "read",
        "fill",
        "title",
        "read-without-fields",
        "draw-without-fields",
        "bulk_create_fields-without-fields",
        "change_version-without-fields",
    ],
)
def test_ppf_2220_writing_keeps_encryption(fields, operation, revision, aes):
    # anyone can open the PDF, but it doesn't allow printing or copying text;
    # writing it removed its encryption, so it allowed both
    stream = with_encryption(text_fields(fields), revision, aes=aes)

    output = operation(stream).read()
    # the cipher too, such as RC4 in revision 4
    assert describe_encryption(output) == describe_encryption(stream)


def test_ppf_2220_rc4_in_revision_4_keeps_its_version():
    # RC4 in revision 4 needs PDF 1.5, and AES needs 1.6, so the output must
    # stay RC4 to match its PDF 1.5 header
    stream = with_encryption(text_fields(["a"]), revision=4, aes=False)
    assert stream.startswith(b"%PDF-1.5")

    output = PdfWrapper(stream).fill({"a": "x"}).read()
    assert output.startswith(b"%PDF-1.5")
    assert describe_encryption(output) == describe_encryption(stream)


def test_ppf_2220_unchanged_encrypted_pdf_keeps_its_bytes():
    # nothing changes a PDF without fields, so it keeps its original bytes,
    # which a signature can cover
    stream = with_encryption(text_fields([]))

    assert PdfWrapper(stream).read() == stream
    # merging one PDF gives a copy of it
    assert PdfArray([PdfWrapper(), PdfWrapper(stream)]).merge().pdf.read() == stream


def test_ppf_2220_edited_wrapper_lets_go_of_original_bytes():
    # read() can't return the original bytes once an edit changed the PDF, so
    # the wrapper stops holding them
    stream = with_encryption(text_fields([]))
    wrapper = PdfWrapper(stream)
    wrapper.title = "Edited"

    # deleting the wrapper frees nothing that held the input; collecting
    # first frees what reading the PDF left behind
    gc.collect()
    held = sys.getrefcount(stream)
    del wrapper
    gc.collect()
    assert sys.getrefcount(stream) == held


def test_ppf_2220_failed_edit_keeps_original_bytes():
    # the font check fails after the new field is added to the PDF; the
    # wrapper goes back to its loaded PDF and its original bytes
    stream = with_encryption(text_fields([]))
    wrapper = PdfWrapper(stream)

    with pytest.raises(InvalidInputError):
        wrapper.bulk_create_fields([Fields.TextField("b", 1, 100, 100, font="Missing")])
    assert wrapper.read() == stream


def test_ppf_2220_encrypted_output_keeps_values():
    stream = with_encryption(text_fields(["a"]))

    output = PdfWrapper(stream).fill({"a": "x"}).read()
    assert PdfWrapper(output).data == {"a": "x"}


def test_ppf_2225_merging_keeps_version():
    form = (
        PdfWrapper(BlankPage())
        .bulk_create_fields([Fields.TextField("a", 1, 100, 700)])
        .change_version("1.7")
    )
    other = PdfWrapper(form.read())

    # merging two PDF 1.7 files gave PDF 1.3
    merged = PdfArray([form, other]).merge().pdf
    assert merged.read().startswith(b"%PDF-1.7")

    # and so did a slice of two pages, which merges them
    two_pages = merged.change_version("2.0")
    assert two_pages.pages[0:2].read().startswith(b"%PDF-2.0")


def test_ppf_2225_merging_and_pages_keep_aes_256_extension():
    # AES-256 in a PDF 1.7 file needs Adobe's extension level 8, which the
    # catalog lists; merging and splitting into pages dropped it
    stream = with_encryption(text_fields(["a"]), revision=6)
    extensions = {"/ADBE": {"/BaseVersion": "/1.7", "/ExtensionLevel": 8}}
    assert stream.startswith(b"%PDF-1.7")
    assert get_extensions(stream) == extensions

    merged = PdfArray([PdfWrapper(stream), PdfWrapper(text_fields(["b"]))]).merge()
    output = merged.pdf.read()
    assert output.startswith(b"%PDF-1.7")
    assert get_extensions(output) == extensions
    assert describe_encryption(output) == describe_encryption(stream)

    page = PdfWrapper(stream).pages[0].read()
    assert get_extensions(page) == extensions


def test_get_desc_in_schema(issue_pdf_directory):
    obj = PdfWrapper(os.path.join(issue_pdf_directory, "757.pdf"))

    assert obj.schema["properties"]["P1_checkbox4[0]"]["description"] == (
        "Part 1. Information About You. Your Full Name. 4. Has your name "
        "legally changed since the issuance of your Permanent Resident Card? "
        "Select Yes. (Proceed to Item Numbers 5. A. through 5. C.)."
    )
    assert obj.schema["properties"]["P1_checkbox4[1]"]["description"] == (
        "Part 1. Information About You. Your Full Name. 4. Has your name "
        "legally changed since the issuance of your Permanent Resident Card? "
        "Select No (Proceed to Item Numbers 6. A. through 6. I.)."
    )
    assert obj.schema["properties"]["P1_checkbox4[2]"]["description"] == (
        "Part 1. Information About You. Your Full Name. 4. Has your name "
        "legally changed since the issuance of your Permanent Resident Card? "
        "Select Not Applicable - I never received my previous card. (Proceed to "
        "Item Numbers 6. A. through 6. I.)."
    )


def test_get_desc_in_schema_radio(issue_pdf_directory):
    obj = PdfWrapper(os.path.join(issue_pdf_directory, "PPF-620.pdf"))

    keys_to_check = []
    for key, value in obj.widgets.items():
        if isinstance(value, Radio) and value.tooltip is not None:
            keys_to_check.append(key)

    for widgets in get_widgets_by_page(obj.read()).values():
        for widget in widgets:
            key = get_widget_key(widget, False)

            if key in keys_to_check:
                assert (
                    widget[Parent][TU] == obj.schema["properties"][key]["description"]
                )


def test_use_full_widget_name_1(issue_pdf_directory, expect_pdf):
    obj = PdfWrapper(
        os.path.join(issue_pdf_directory, "PPF-939.pdf"), use_full_widget_name=True
    ).fill(
        {
            "topmostSubform[0].Page1[0].c1_3[1]": False,
            "topmostSubform[0].Page1[0].FilingStatus_ReadOrder[0].c1_3[1]": True,
        }
    )

    expect_pdf(obj.read())


def test_use_full_widget_name_2(issue_pdf_directory, expect_pdf):
    obj = PdfWrapper(
        os.path.join(issue_pdf_directory, "PPF-939.pdf"), use_full_widget_name=True
    ).fill(
        {
            "topmostSubform[0].Page1[0].c1_3[1]": True,
            "topmostSubform[0].Page1[0].FilingStatus_ReadOrder[0].c1_3[1]": False,
        }
    )

    expect_pdf(obj.read())


def test_use_full_widget_name_both(issue_pdf_directory):
    obj = PdfWrapper(
        os.path.join(issue_pdf_directory, "PPF-939.pdf"), use_full_widget_name=True
    ).fill(
        {
            "topmostSubform[0].Page1[0].c1_3[1]": True,
            "topmostSubform[0].Page1[0].FilingStatus_ReadOrder[0].c1_3[1]": True,
        }
    )

    assert (
        obj.read()
        == PdfWrapper(os.path.join(issue_pdf_directory, "PPF-939.pdf"))
        .fill(
            {
                "c1_3[1]": True,
            }
        )
        .read()
    )


def test_merge_sejda_pdf_forms(issue_pdf_directory):
    data = [
        {"name": "John", "dob": "1990-01-01", "note": "test1"},
        {"name": "James", "dob": "1992-06-15", "note": "test2"},
        {"name": "Dan", "dob": "1988-12-30", "note": "test3"},
    ]

    obj, _ = PdfArray(
        PdfWrapper(
            os.path.join(issue_pdf_directory, "PPF-884.pdf"), need_appearances=True
        ).fill(each)
        for each in data
    ).merge()

    result = PdfReader(BytesIO(obj.read()))

    for i, page in enumerate(result.pages):
        page_data = data[i]
        for widget in page.annotations or []:
            key = get_widget_key(widget, use_full_widget_name=False)
            assert key is not None
            for k, v in page_data.items():
                if key.startswith(k):
                    assert widget[Parent][V] == v


def test_xfa_to_regular_form(issue_pdf_directory, expect_pdf):
    obj = PdfWrapper(
        os.path.join(issue_pdf_directory, "1087.pdf"), need_appearances=True
    ).fill(
        {
            "G28CheckBox[0]": True,
            "Pt1Line1a_FamilyName[0]": "Mylastname",
            "Pt1Line1b_GivenName[0]": "Myfirstname",
            "Line2_CompanyName[0]": "The company LLC",
        }
    )

    # widgets on each page share a short name but keep their own values,
    # since the key isn't filled
    barcodes = [
        annot.get_object()[V]
        for page in PdfReader(BytesIO(obj.read())).pages
        for annot in page_annotations(page)
        if annot.get_object().get("/T") == "PDF417BarCode1[0]"
    ]
    assert barcodes == [f"I-140|06/07/24|{page}" for page in range(1, 9)]
    expect_pdf(obj.read(), encrypted=True)


def test_ppf_1153_thai_appearances(issue_pdf_directory, font_samples, expect_pdf):
    form = PdfWrapper(
        os.path.join(issue_pdf_directory, "PPF-1153.pdf"),
        generate_appearance_streams=True,
    )
    form.register_font(
        "Default", os.path.join(font_samples, "NotoSansThai-Regular.ttf")
    )
    for widget in form.widgets.values():
        widget.font = "Default"
    form.fill(
        {
            "AgreementId": "AGM-250800001",
            "CustomerName": "Channarong Aranchaiya",
            "AgreementDate": "19 สิงหาคม 2025",
            "TotalAmount": "1,284.00 บาท ( หนึ่งพันสองร้อยแปดสิบสี่บาทถ้วน )",
        }
    )
    expect_pdf(form.read())


def test_full_widget_name(issue_pdf_directory):
    obj = PdfWrapper(
        os.path.join(issue_pdf_directory, "PPF-1159.pdf"), use_full_widget_name=True
    )

    assert "Ancestry.Page 1" in obj.widgets


def test_extract_multiline_property(issue_pdf_directory):
    obj = PdfWrapper(os.path.join(issue_pdf_directory, "PPF-1162.pdf"))

    for k, v in obj.widgets.items():
        assert k is not None
        if "AdditionalInfo" in k:
            assert v.multiline


def test_get_dropdown_choices(issue_pdf_directory, expect_pdf):
    obj = PdfWrapper(os.path.join(issue_pdf_directory, "PPF-1213.pdf")).fill(
        {
            "Dropdown8": 1,
            "Dropdown9": 2,
            "Dropdown10": 3,
            "Dropdown11": 4,
        }
    )

    expect_pdf(obj.read())


def test_sejda_multiline(issue_pdf_directory, expect_pdf):
    paragraph = (
        "Lorem ipsum dolor sit amet, consectetur adipiscing elit. Maecenas rhoncus "
        "est turpis, vitae hendrerit magna vestibulum in. Nulla maximus consectetur "
        "varius. Ut lectus nulla, malesuada at felis dictum, tristique lacinia "
        "lacus. Phasellus vehicula dui a orci aliquam, at tempus orci consequat. "
        "Maecenas sagittis auctor magna, a scelerisque urna ullamcorper at. Nam "
        "pellentesque faucibus condimentum. In hac habitasse platea dictumst."
    )
    obj = PdfWrapper(os.path.join(issue_pdf_directory, "PPF-1349.pdf")).fill(
        {
            "Nombre corp": paragraph,
            "Nombre rep": paragraph,
            "Nombre bnf": paragraph,
            "Poblacion CERREM corp": paragraph,
            "Poblacion CERREM rep": paragraph,
            "Poblacion CERREM bnf": paragraph,
        },
        readonly=True,
    )

    expect_pdf(obj.read())


def test_not_merge_metadata():
    pdf_stream = BytesIO(PdfWrapper(BlankPage()).read())
    writer = PdfWriter(pdf_stream)
    writer.add_metadata(
        {
            "/test_key": "test_value",
            "/other_key": "other_value",
        }
    )
    writer.write(pdf_stream)
    pdf_stream.seek(0)
    wrapper = PdfWrapper(pdf_stream)
    wrapper.bulk_create_fields(
        [Fields.TextField(name="Test", page_number=1, x=100, y=400)]
    )
    new_stream = BytesIO(wrapper.read())
    reader = PdfReader(new_stream)
    metadata = reader.metadata or {}
    assert metadata["/test_key"] == "test_value"
    assert metadata["/other_key"] == "other_value"


def test_dropdown_tutorial(expect_pdf):
    obj = PdfWrapper(BlankPage(width=612, height=792) * 3)
    obj.generate_coordinate_grid(margin=100, color=(0, 0, 1))

    obj.bulk_create_fields(
        [
            Fields.TextField(
                name="text_field_custom_text",
                page_number=1,
                x=100,
                y=700,
                font_size=25,
                font_color=(1, 0, 0),
            ),
            Fields.TextField(
                name="text_field_misc",
                page_number=1,
                x=100,
                y=600,
                alignment=2,
                max_length=5,
            ),
            Fields.TextField(
                name="text_field_paragraph",
                page_number=1,
                x=100,
                y=400,
                width=200,
                height=100,
                multiline=True,
            ),
            Fields.RadioGroup(
                name="radio",
                page_number=1,
                x=[300, 400, 500],
                y=[700, 700, 700],
            ),
            Fields.RadioGroup(
                name="radio_cutomized",
                page_number=1,
                x=[300, 400, 500],
                y=[600, 600, 600],
                size=50,
                shape="square",
                button_style="diamond",
                tick_color=(0, 0, 1),
            ),
            Fields.DropdownField(
                name="dropdown",
                page_number=2,
                x=100,
                y=600,
                options=["dog", "cat", "fish"],
            ),
        ]
    )

    expect_pdf(obj.read())


@pytest.mark.parametrize(
    ("raw", "text"),
    [(b"Hello", "Hello"), (b"\xa0", "€"), (b"\xfe\xff\x4e\x2d", "中"), (b"", "")],
)
def test_ppf_2256_text_stream(template_stream, assert_round_trip, raw, text):
    with pikepdf.open(BytesIO(template_stream)) as pdf:
        get_field(pdf, "test").V = pdf.make_stream(raw)
        stream = save(pdf)

    form = PdfWrapper(stream, need_appearances=True, generate_appearance_streams=True)
    assert form.widgets["test"].value == text
    assert_round_trip(form, {"test": text})
    widget = find_widget(form.read(), "test")
    assert widget["/V"].get_data() == raw
    if text == "Hello":
        assert b"(Hello) Tj" in widget["/AP"]["/N"].get_data()
    elif text == "中":
        assert "/AP" not in widget


def test_ppf_2256_inherited_text_stream(template_stream, assert_round_trip):
    stream = under_parents(template_stream, ["test"], "child")
    with pikepdf.open(BytesIO(stream)) as pdf:
        parent = get_field(pdf, "test")
        parent.V = pdf.make_stream(b"Hello")
        stream = save(pdf)

    form = PdfWrapper(stream, need_appearances=True, generate_appearance_streams=True)
    assert_round_trip(form, {"child": "Hello"})
    widget = find_widget(form.read(), "child")
    assert "/V" not in widget
    assert widget["/Parent"]["/V"].get_data() == b"Hello"
    assert b"(Hello) Tj" in widget["/AP"]["/N"].get_data()


@pytest.mark.parametrize(
    ("filter_name", "raw", "params", "expected"),
    [
        ("/FooDecode", b"Hello", None, None),
        ("/FlateDecode", b"not zlib", None, ""),
        ("/ASCII85Decode", b"\xff\xfe\xfd~>", None, None),
        (
            "/FlateDecode",
            zlib.compress(b"Hello"),
            {"Predictor": 12, "Columns": -1},
            None,
        ),
        ("/FlateDecode", zlib.compress(b"Hello"), {"Predictor": 12, "Colors": 0}, None),
        (
            "/FlateDecode",
            zlib.compress(b"Hello"),
            {"Predictor": 12, "BitsPerComponent": 3},
            None,
        ),
        ("/ASCIIHexDecode", b"\xc2>", None, None),
    ],
)
def test_ppf_2256_unreadable_stream(
    template_stream, assert_round_trip, filter_name, raw, params, expected
):
    with pikepdf.open(BytesIO(template_stream)) as pdf:
        field = get_field(pdf, "test")
        field.V = pdf.make_stream(raw)
        field.V.Filter = pikepdf.Name(filter_name)
        if params is not None:
            field.V.DecodeParms = pikepdf.Dictionary(**params)
        stream = save(pdf)

    form = PdfWrapper(stream, need_appearances=True, generate_appearance_streams=True)
    assert form.data["test"] == expected
    form.fill({"test_2": "Updated"})
    assert_round_trip(form, {"test": expected, "test_2": "Updated"})
    with pikepdf.open(BytesIO(form.read())) as pdf:
        field = get_field(pdf, "test")
        assert field.V.Filter == filter_name
        assert field.V.read_raw_bytes() == raw
        if expected == "":
            # an empty field without an appearance is left to PDF viewers
            assert "/AP" not in field
        else:
            # qpdf can't read the text, so it draws none
            assert b"() Tj" in field.AP.N.read_bytes()


@pytest.mark.parametrize("raw", [b"\x7f", b"\xfe\xff\x00", b"\xfe\xff\xd8\x00"])
def test_ppf_2259_malformed_text_values(template_stream, raw, assert_round_trip):
    with pikepdf.open(BytesIO(template_stream)) as pdf:
        get_field(pdf, "test").V = pdf.make_stream(raw)
        get_field(pdf, "test_2").V = pikepdf.String(raw)
        stream = save(pdf)

    form = PdfWrapper(stream)
    assert form.widgets["test"].value is None
    assert form.widgets["test_2"].value is None
    form.fill({"test_3": "Updated"})
    assert_round_trip(form, {"test": None, "test_2": None, "test_3": "Updated"})
    with pikepdf.open(BytesIO(form.read())) as pdf:
        assert get_field(pdf, "test").V.read_bytes() == raw
        assert bytes(get_field(pdf, "test_2").V) == raw


@pytest.mark.parametrize("need_appearances", [False, True])
def test_ppf_2253_repeated_font_registration(
    template_stream, font_samples, need_appearances
):
    form = PdfWrapper(template_stream, need_appearances=need_appearances)
    font = os.path.join(font_samples, "LiberationSerif-Regular.ttf")
    initial = count_font_files(form.read())
    form.register_font("body", font)
    first = form.read()
    assert count_font_files(first) == initial + 1

    with open(font, "rb") as source:
        form.register_font("body", source.read())
    output = form.read()
    assert count_font_files(output) == initial + 1
    assert get_font_resources(output) == get_font_resources(first)


@pytest.mark.parametrize("use_full_widget_name", [False, True])
def test_ppf_2276_fill_keeps_unsupported_field_with_short_name(use_full_widget_name):
    # "private.item" has a field type PyPDFForm doesn't support, and the text
    # fields "standard.item" and "copy.item" have its short name
    names = ["private", "standard", "copy"]
    stream = under_parents(
        text_fields(names, {"private": "keep", "standard": "edit", "copy": "edit"}),
        names,
        "item",
    )
    with pikepdf.open(BytesIO(stream)) as pdf:
        get_field(pdf, "private").Kids[0].FT = pikepdf.Name("/Unknown")
        stream = save(pdf)

    form = PdfWrapper(stream, use_full_widget_name=use_full_widget_name)
    if use_full_widget_name:
        assert form.data == {"standard.item": "edit", "copy.item": "edit"}
        output = form.fill({"standard.item": "changed"}).read()
    else:
        assert form.data == {"item": "edit"}
        output = form.fill({"item": "changed"}).read()

    # text fields that share the short name are still filled together
    with pikepdf.open(BytesIO(output)) as pdf:
        assert {
            str(field.T): str(field.Kids[0].V) for field in pdf.Root.AcroForm.Fields
        } == {
            "private": "keep",
            "standard": "changed",
            "copy": "edit" if use_full_widget_name else "changed",
        }


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        (Fields.CheckBoxField, True, {"standard.item": True}),
        (Fields.DropdownField, 1, {"standard.item": 1}),
        (Fields.ImageField, "sample_image.jpg", {"standard.item": None}),
        (Fields.ImageField, "sample_image.jpg", {}),
        (Fields.SignatureField, "sample_signature.png", {}),
    ],
    ids=["checkbox", "dropdown", "image", "image-on-page", "signature"],
)
def test_ppf_2276_fill_keeps_unsupported_field_of_other_types(
    request, image_samples, assert_annotations_preserved, field, value, expected
):
    # "private.item" has a field type PyPDFForm doesn't support, and
    # "standard.item" has its short name
    options = {"options": ["foo", "bar"]} if field is Fields.DropdownField else {}
    created = (
        PdfWrapper(BlankPage())
        .bulk_create_fields(
            [
                Fields.TextField(name="private", page_number=1, x=100, y=100),
                field(name="standard", page_number=1, x=100, y=300, **options),
            ]
        )
        .fill({"private": "keep"})
        .read()
    )
    stream = under_parents(created, ["private", "standard"], "item")
    with pikepdf.open(BytesIO(stream)) as pdf:
        get_field(pdf, "private").Kids[0].FT = pikepdf.Name("/Unknown")
        stream = save(pdf)

    if isinstance(value, str):
        value = os.path.join(image_samples, value)
    form = drawing_signatures(PdfWrapper(stream))
    if request.node.callspec.id == "image-on-page":
        drawing_images(form)
    output = form.fill({"item": value}).read()

    # an image shown in its widget changes only that widget, and a drawn image
    # or signature removes only its own widget
    assert PdfWrapper(output, use_full_widget_name=True).data == expected
    assert_annotations_preserved(stream, output, ["standard.item"])


@pytest.mark.parametrize("indirect", [False, True], ids=["direct", "indirect"])
@pytest.mark.parametrize("kind", ["string", "action", "name"])
def test_ppf_2277_merge_and_pages_resolve_named_destination(kind, indirect):
    # a link on page 1 names its destination on page 2; with indirect, the
    # link's /Subtype, or its action's /S, is a reference
    form = PdfWrapper(build_named_destination_link(kind, indirect))
    blank = PdfWrapper(BlankPage())

    # a merged PDF has no names, so the link goes straight to the page, also
    # when the pages move and when two copies use the same name
    for pdfs, expected in (
        ([form, blank], [(1, 2, ["/Fit"])]),
        ([blank, form], [(2, 3, ["/Fit"])]),
        ([form, form], [(1, 2, ["/Fit"]), (3, 4, ["/Fit"])]),
    ):
        assert get_link_targets(PdfArray(pdfs).merge().pdf.read()) == expected

    # page 2 isn't copied with page 1, so the link is removed, as in a slice
    assert get_link_targets(form.pages[0].read()) == []
    assert get_link_targets(form.pages[0:2].read()) == []

    # a copy of the whole PDF keeps the name
    name = "/target" if kind == "name" else "target"
    assert get_link_targets(PdfArray([form]).merge().pdf.read()) == [(1, name, [])]


@pytest.mark.parametrize("indirect", [False, True], ids=["direct", "indirect"])
def test_ppf_2277_named_destination_lookup(indirect):
    # with indirect, the /S of page 1's opening action is a reference
    form = PdfWrapper(build_named_destination_tables(indirect))

    # a name in one table is found in the other, the first destination of a
    # name is used, and a name without a destination is kept
    page = form.pages[0].read()
    assert get_link_targets(page) == [(1, 1, ["/Fit"]), (1, "bad", [])]
    merged = PdfArray([PdfWrapper(BlankPage()), form]).merge().pdf.read()
    assert get_link_targets(merged) == [
        (2, 3, ["/XYZ", "0", "500", "0"]),
        (2, 2, ["/Fit"]),
        (2, 3, ["/Fit"]),
        (2, "bad", []),
    ]

    # the page's GoTo action to page 2 is removed from page 1 alone, and
    # goes to the page in the merged PDF
    with pikepdf.open(BytesIO(page)) as pdf:
        assert "/O" not in pdf.pages[0].obj.AA
    with pikepdf.open(BytesIO(merged)) as pdf:
        assert pdf.pages[1].obj.AA.O.D[0].objgen == pdf.pages[2].obj.objgen


def test_ppf_2277_named_destination_string_bytes():
    # (target) names page 1 and its UTF-16 form names page 2; the name tree
    # tells them apart by their bytes, though pypdf reads both as "target"
    form = PdfWrapper(build_named_destination_bytes())
    merged = PdfArray([PdfWrapper(BlankPage()), form]).merge().pdf.read()
    assert get_link_targets(merged) == [(2, 2, ["/Fit"]), (2, 3, ["/Fit"])]
    assert get_link_targets(form.pages[0].read()) == [(1, 1, ["/Fit"])]


def test_ppf_2278_repeated_font_registration_keeps_one_copy(
    template_stream, font_samples
):
    form = PdfWrapper(template_stream)
    path = os.path.join(font_samples, "LiberationSerif-Regular.ttf")
    form.register_font("body", path)
    [(_, font)] = vars(form)["_font_register_events"]
    # each registration reads the file into new bytes
    for _ in range(3):
        form.register_font("body", path)

    events = vars(form)["_font_register_events"]
    assert events == [("body", font)]
    assert events[0][1] is font
    with patch.object(reportlab_fonts, "TTFont", wraps=reportlab_fonts.TTFont) as make:
        form.draw([RawElements.RawText("Example", 1, 100, 100, font="body")])
    assert make.call_count == 1


def test_ppf_2278_registering_earlier_font_again_selects_it(
    template_stream, font_samples
):
    fonts = {}
    for style in ("Regular", "Bold"):
        path = os.path.join(font_samples, f"LiberationSerif-{style}.ttf")
        with open(path, "rb") as source:
            fonts[style] = source.read()
    form = PdfWrapper(template_stream)
    for style in ("Regular", "Bold", "Regular"):
        form.register_font("body", fonts[style])
    page = form.pages[0]
    merged = PdfArray([form, PdfWrapper(template_stream)]).merge().pdf

    for each in (form, page, merged):
        with patch.object(
            reportlab_fonts, "TTFont", wraps=reportlab_fonts.TTFont
        ) as make:
            each.draw([RawElements.RawText("Example", 1, 100, 100, font="body")])
        # only the latest font of the name is parsed to draw
        [call] = make.call_args_list
        assert call.args[1].getvalue() == fonts["Regular"]
        each.widgets["test"].font = "body"
        reader = PdfReader(BytesIO(each.read()))
        assert font_of_widget(reader, "test")["/BaseFont"] == "/LiberationSerif-Regular"


@pytest.mark.parametrize("multiline", [False, True])
@pytest.mark.parametrize("changed", [False, True])
def test_ppf_2302_password_appearances(multiline, changed, assert_valid_appearances):
    form = PdfWrapper(BlankPage(), generate_appearance_streams=True)
    form.bulk_create_fields(
        [
            Fields.TextField("pin", 1, 50, 700, width=200, height=30),
            Fields.TextField("name", 1, 50, 600, width=200, height=30),
        ]
    )
    template = BytesIO()
    with pikepdf.open(BytesIO(form.fill({"pin": "******"}).read())) as pdf:
        pin = pdf.pages[0].Annots[0]
        pin.Ff = (1 << 13) | (1 << 12 if multiline else 0)
        pin.V = "secret"
        masked = pin.AP.N.read_bytes()
        assert b"******" in masked
        pdf.save(template)

    data = {"name": "Alice"}
    if changed:
        data["pin"] = "newpin"
    filled = (
        PdfWrapper(template.getvalue(), generate_appearance_streams=True)
        .fill(data)
        .read()
    )
    reopened = PdfWrapper(filled, generate_appearance_streams=True).read()
    for output in (filled, reopened):
        assert_valid_appearances(output)
        with pikepdf.open(BytesIO(output)) as pdf:
            pin, name = pdf.pages[0].Annots
            assert b"Alice" in name.AP.N.read_bytes()
            if changed:
                assert pin.V == "newpin"
                assert "/AP" not in pin
            else:
                assert pin.V == "secret"
                assert pin.AP.N.read_bytes() == masked


@pytest.mark.parametrize(
    ("rect", "message"),
    [
        (None, "/Rect must be an array of at least four numbers"),
        (pikepdf.Name.Invalid, "/Rect must be an array of at least four numbers"),
        ([], "/Rect must be an array of at least four numbers"),
        ([0, 0, 100], "/Rect must be an array of at least four numbers"),
        ([0, 0, True, 20], "/Rect[2] is not a number"),
        (["0", 0, 100, 20], "/Rect[0] is not a number"),
        ([0, pikepdf.Name.Invalid, 100, 20], "/Rect[1] is not a number"),
        ([0, 0, 100, None], "/Rect[3] is not a number"),
    ],
)
def test_ppf_2304_invalid_field_rect(template_stream, rect, message):
    with pikepdf.open(BytesIO(template_stream)) as pdf:
        field = get_field(pdf, "test")
        if rect is None:
            del field.Rect
        else:
            field.Rect = rect
        stream = save(pdf)

    with pytest.raises(UnsupportedFeatureError) as error:
        PdfWrapper(stream)
    assert (
        str(error.value) == f"Field 'test': Cannot read the field rectangle: {message}."
    )


def test_ppf_2304_indirect_rect_with_extra_entry(template_stream):
    with pikepdf.open(BytesIO(template_stream)) as pdf:
        get_field(pdf, "test").Rect = pdf.make_indirect(
            pikepdf.Array([10.5, 20, -5, 0, None])
        )
        stream = save(pdf)

    widget = PdfWrapper(stream).widgets["test"]
    assert (widget.x, widget.y, widget.width, widget.height) == (10.5, 20, 15.5, 20)


@pytest.mark.parametrize("resize_first", [False, True])
def test_ppf_2306_resize_without_form_fonts(resize_first, assert_valid_appearances):
    form = PdfWrapper(BlankPage(), generate_appearance_streams=True)
    form.bulk_create_fields(
        [
            Fields.TextField("text", 1, 50, 700, width=200, height=30),
            Fields.DropdownField("choice", 1, 50, 600, options=["one", "two"]),
            Fields.TextField("other", 1, 50, 500),
        ]
    )
    data = {"text": "abc", "choice": 1, "other": "kept"}
    if not resize_first:
        form.fill(data)
    form.widgets["text"].width = 150
    form.widgets["choice"].height = 40
    if resize_first:
        form.fill(data)

    output = form.read()
    for stream in (output, PdfWrapper(output, generate_appearance_streams=True).read()):
        assert_valid_appearances(stream)
        with pikepdf.open(BytesIO(stream)) as pdf:
            text = get_field(pdf, "text")
            choice = get_field(pdf, "choice")
            other = get_field(pdf, "other")
            assert text.V == "abc"
            assert "/AP" not in text
            assert choice.V == "two"
            assert "/AP" not in choice
            assert b"(kept) Tj" in other.AP.N.read_bytes()
            assert "/Helv" in other.AP.N.Resources.Font


@pytest.mark.parametrize(
    ("prefix", "appearance", "value", "keep"),
    [
        # Missing or malformed font settings and stray braces.
        (b"", None, "abc", False),
        (b"", "0 g", "abc", False),
        (b"", "/Helv Tf 0 g", "abc", False),
        (b"", "/Helv bad Tf 0 g", "abc", False),
        (b"", "/Nope 12 Tf {0} 0 g", "abc", False),
        (b"", "/Helv 12 Tf {0} 0 g", "abc", True),
        (b"", "/Helv 12 Tf {0} 0 g", "é€", True),
        (b"", "/Helv 12 Tf /Nope 12 Tf {0} 0 g", "abc", False),
        # Fonts set before the section, restored by Q or selected by gs.
        (b"/Helv 12 Tf", None, "abc", True),
        (b"/Helv 12 Tf", "0 g", "abc", True),
        (b"/Helv 12 Tf", "/Helv Tf 0 g", "abc", False),
        (b"q /Helv 12 Tf Q", "0 g", "abc", False),
        (b"/Helv 12 Tf Q", "0 g", "abc", True),
        (b"", "/Helv 12 Tf q /Nope 12 Tf Q 0 g", "abc", True),
        (b"", "/Nope 12 Tf q /Helv 12 Tf Q 0 g", "abc", False),
        (b"", "/Helv 12 Tf q /Nope 12 Tf Q {0} 0 g", "abc", True),
        (b"", "/Nope 12 Tf q /Helv 12 Tf Q {0} 0 g", "abc", False),
        (b"", "/GS1 gs 0 g", "abc", True),
        (b"/Helv 12 Tf", "/GS2 gs 0 g", "abc", True),
        # The active font and qpdf can use different encodings.
        (b"/Helv 12 Tf", "0 g", "é€", False),
        (b"", "/GS1 gs 0 g", "é€", False),
        (b"", "/Helv 12 Tf q /Nope 12 Tf Q 0 g", "é€", False),
        # qpdf writes WinAnsi bytes, but Q restores the MacRoman font.
        (b"", "/Mac 12 Tf q /Helv 12 Tf Q 0 g", "abc", True),
        (b"", "/Mac 12 Tf q /Helv 12 Tf Q 0 g", "café", False),
        # Open strings, arrays and dictionaries can hide the text draw.
        (b"", "/Helv 12 Tf ( 0 g", "abc", False),
        (b"", "/Helv 12 Tf < 0 g", "abc", False),
        (b"", "/Helv 12 Tf [ 0 g", "abc", False),
        (b"", "/Helv 12 Tf << 0 g", "abc", False),
        (b"", "/Helv 12 Tf [3 2] 0 d 0 g", "abc", True),
    ],
)
def test_ppf_2312_unreadable_font(
    prefix, appearance, value, keep, assert_valid_appearances
):
    form = PdfWrapper(BlankPage()).bulk_create_fields(
        [Fields.TextField("test", 1, 50, 700, width=200, height=30)]
    )
    background = b"0.9 g 0 0 200 30 re f " + prefix
    with pikepdf.open(BytesIO(form.read())) as pdf:
        field = get_field(pdf, "test")
        if appearance is None:
            del field.DA
        else:
            field.DA = appearance
        normal = field.AP.N
        normal.write(background + b" /Tx BMC q BT 2 10 Td (old) Tj ET Q EMC")
        normal.Resources.Font.Helv.Encoding = pikepdf.Name.WinAnsiEncoding
        normal.Resources.Font.Mac = font_resources(
            encoding=pikepdf.Name.MacRomanEncoding
        )(pdf).Font.F1
        normal.Resources.ExtGState = graphics_state_resources(pdf).ExtGState
        normal.Resources.ExtGState.GS1.Font[0].Encoding = pikepdf.Name.WinAnsiEncoding
        template = save(pdf)

    filled = PdfWrapper(template, generate_appearance_streams=True)
    output = filled.fill({"test": value}).read()
    for stream in (output, PdfWrapper(output, generate_appearance_streams=True).read()):
        assert_valid_appearances(stream)
        with pikepdf.open(BytesIO(stream)) as pdf:
            field = get_field(pdf, "test")
            assert str(field.V) == value
            if keep:
                assert field.AP.N.read_bytes().startswith(background)
                assert any(
                    bytes(args[0]) == value.encode("cp1252")
                    for args, _ in pikepdf.parse_content_stream(field.AP.N, "Tj")
                )
            else:
                assert "/AP" not in field


def test_ppf_2343_import_leaves_unicode_tables_unloaded(pytestconfig):
    # A new process, since tests in this one may have loaded them already.
    # This process already covers the import, so coverage doesn't trace it.
    env = {**os.environ}
    env.pop("COVERAGE_PROCESS_CONFIG", None)
    env.pop("COVERAGE_PROCESS_START", None)
    tables = ["fontTools.agl", "fontTools.encodings", "fontTools.unicodedata"]
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            f"import sys, PyPDFForm; print([m for m in {tables!r} if m in sys.modules])",
        ],
        cwd=pytestconfig.rootpath,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )

    assert result.stdout == "[]\n"


# where Acrobat paints image_1's icon in the PDF of #2345, from the widget's
# lower left corner: two points inside its edges
PPF_2345_ICON_AREA = (2, 2, 226.626, 149.158)


@pytest.mark.parametrize(
    "options",
    [{}, {"need_appearances": True}, {"generate_appearance_streams": True}],
    ids=["default", "need-appearances", "generate-appearance-streams"],
)
def test_ppf_2345_acrobat_keeps_image_button(
    issue_pdf_directory, sample_template_with_image_field, image_samples, options
):
    # Acrobat imported the PNG into image_1 and kept the button, whose icon has
    # the PNG's pixels without its alpha channel, and no value; writing the
    # PDF in each appearance mode keeps it
    image = os.path.join(image_samples, "sample_png_image.png")
    with open(os.path.join(issue_pdf_directory, "PPF-2345.pdf"), "rb") as f:
        reference = f.read()
    obj = PdfWrapper(reference, **options)

    for stream in (reference, obj.read()):
        assert_image_button(
            stream,
            sample_template_with_image_field,
            "image_1",
            image,
            PPF_2345_ICON_AREA,
            keeps_alpha=False,
        )
    reader = PdfReader(BytesIO(reference))
    assert len(reader.root_object["/AcroForm"]["/Fields"]) == 7
    assert len(reader.pages[0]["/Annots"]) == 4
    assert obj.data["image_1"] is None


@pytest.mark.parametrize(
    "options",
    [{}, {"need_appearances": True}, {"generate_appearance_streams": True}],
    ids=["default", "need-appearances", "generate-appearance-streams"],
)
def test_ppf_2345_fill_draws_image_on_page(
    sample_template_with_image_field, image_samples, options
):
    # filling image_1 with draw_on_page removes the button and draws the PNG,
    # with its alpha channel, over the button's rectangle, and keeps the
    # appearance setting
    image = os.path.join(image_samples, "sample_png_image.png")
    obj = drawing_images(PdfWrapper(sample_template_with_image_field, **options))
    stream = obj.fill({"image_1": image}).read()

    assert_drawn_image(stream, sample_template_with_image_field, "image_1", image)
    reader = PdfReader(BytesIO(stream))
    acroform = reader.root_object["/AcroForm"]
    assert len(acroform["/Fields"]) == 6
    assert len(reader.pages[0]["/Annots"]) == 3
    assert bool(acroform.get("/NeedAppearances")) is ("need_appearances" in options)
    assert "image_1" not in PdfWrapper(stream).widgets


def test_ppf_2345_image_checks_tell_fills_apart(
    issue_pdf_directory, sample_template_with_image_field, image_samples
):
    # the Acrobat save fails the drawing check, a fill with draw_on_page fails
    # the button check, and the blank template fails both
    template = sample_template_with_image_field
    image = os.path.join(image_samples, "sample_png_image.png")
    with open(os.path.join(issue_pdf_directory, "PPF-2345.pdf"), "rb") as f:
        reference = f.read()
    drawn = drawing_images(PdfWrapper(template)).fill({"image_1": image}).read()

    for stream in (reference, template):
        with pytest.raises(AssertionError, match="the template's without image_1"):
            assert_drawn_image(stream, template, "image_1", image)
    with pytest.raises(AssertionError, match="the fields or annotations changed"):
        assert_image_button(drawn, template, "image_1", image, PPF_2345_ICON_AREA)
    with pytest.raises(AssertionError, match="image_1 has no icon"):
        assert_image_button(template, template, "image_1", image, PPF_2345_ICON_AREA)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            partial(without_icon_use, name="image_1"),
            "the /N appearance of image_1 paints 0 images",
        ),
        (
            partial(with_copied_icon, name="image_1"),
            "the /N appearance of image_1 doesn't invoke the icon",
        ),
        (
            partial(with_gray_rollover, name="image_1"),
            "the /R appearance of image_1 paints 0 images",
        ),
        (
            partial(with_field_entry, name="image_1", key="/V", value="image"),
            "image_1 has a value",
        ),
        (
            partial(
                with_field_entry,
                name="image_1",
                key="/S",
                value=pikepdf.Name.ResetForm,
                inside=("/A",),
            ),
            "image_1 changed its action",
        ),
        (
            partial(
                with_field_entry,
                name="image_1",
                key="/BBox",
                value=pikepdf.Array([0, 0, 1, 1]),
                inside=("/MK", "/I"),
            ),
            r"the /N appearance of image_1 is clipped to \(172\.41, 60\.97, 172\.528",
        ),
        (
            partial(
                with_appearance_content,
                name="image_1",
                old=b"2 2 226.626 149.158 re",
                new=b"2 2 1 1 re",
            ),
            r"the /N appearance of image_1 is clipped to \(172\.41, 60\.97, 173\.41",
        ),
        (
            partial(
                with_appearance_content,
                name="image_1",
                old=b"2 2 226.626 149.158 re",
                new=b"2 2 m 228.626 2 l 228.626 151.158 l h",
            ),
            "the /N appearance of image_1 is clipped to a path the check can't measure",
        ),
        (
            partial(
                with_appearance_block_last,
                name="image_1",
                block=b"q\n0.501968 g\n0 0 230.626 153.158 re\nf\nQ\n",
            ),
            "the /N appearance of image_1 fills over the picture",
        ),
        (
            partial(
                with_appended_appearance,
                name="image_1",
                content=b"\n0 g 2 2 m 228.626 2 l 228.626 151.158 l h f\n",
            ),
            (
                "the /N appearance of image_1 fills a path over the picture that the "
                "check can't measure"
            ),
        ),
        (
            partial(with_flipped_images, color_space="/DeviceRGB", size=(1920, 1080)),
            "the /N appearance of image_1 has other pixels",
        ),
        (
            partial(
                with_appearance_graphics_state,
                name="image_1",
                parameters={"/ca": 0},
            ),
            "the /N appearance of image_1 is painted with /ca 0",
        ),
        (
            partial(
                with_appearance_graphics_state,
                name="image_1",
                parameters={},
                soft_mask=True,
            ),
            "the /N appearance of image_1 is painted with /SMask",
        ),
        (
            partial(
                with_appearance_graphics_state,
                name="image_1",
                parameters={"/BM": pikepdf.Array([pikepdf.Name.Multiply])},
            ),
            "the /N appearance of image_1 is painted with /BM /Multiply",
        ),
        (
            partial(with_optional_widget, name="image_1", membership=hidden_group),
            "^image_1 is in optional content that is off by default",
        ),
        (
            partial(with_optional_icon, name="image_1", membership=hidden_group),
            "the /N appearance of image_1 is in optional content that is off",
        ),
        (
            partial(with_marked_appearance, name="image_1", membership=hidden_group),
            "the /N appearance of image_1 is in optional content that is off",
        ),
        (
            partial(with_optional_icon, name="image_1", membership=all_on_membership),
            "the /N appearance of image_1 is in optional content that is off",
        ),
        (
            partial(with_optional_icon, name="image_1", membership=negated_membership),
            "the /N appearance of image_1 is in optional content that is off",
        ),
        (
            partial(with_optional_icon, name="image_1", membership=viewed_off_group),
            "the /N appearance of image_1 is in optional content that is off",
        ),
        (partial(with_page_content, number=1), "page 1 draws something else"),
        (
            partial(without_soft_masks, size=(190, 30)),
            "page 1 draws something else",
        ),
        (
            partial(with_registered_groups, number=1, shown=False),
            "page 1 changes which parts of its drawing are hidden",
        ),
    ],
    ids=[
        "unused-icon",
        "copied-icon",
        "placeholder-rollover",
        "value",
        "action-type",
        "icon-bounds",
        "clip",
        "path-clip",
        "background-last",
        "path-fill-last",
        "flipped",
        "alpha",
        "soft-mask",
        "blend-mode",
        "hidden-widget",
        "hidden-icon",
        "hidden-marked-content",
        "hidden-all-on",
        "hidden-expression",
        "hidden-on-view",
        "page-content",
        "page-image-mask",
        "hidden-watermark",
    ],
)
def test_ppf_2345_image_button_check_rejects_edits(
    issue_pdf_directory,
    sample_template_with_image_field,
    image_samples,
    change,
    message,
):
    # each edit of the Acrobat save breaks something that the check requires
    with open(os.path.join(issue_pdf_directory, "PPF-2345.pdf"), "rb") as f:
        stream = change(f.read())

    with pytest.raises(AssertionError, match=message):
        assert_image_button(
            stream,
            sample_template_with_image_field,
            "image_1",
            os.path.join(image_samples, "sample_png_image.png"),
            PPF_2345_ICON_AREA,
            keeps_alpha=False,
        )


@pytest.mark.parametrize(
    ("expectations", "message"),
    [
        ({"keeps_alpha": True}, "the /N appearance of image_1 has no soft mask"),
        (
            {"area": (0, 0, 230.626, 153.158)},
            "the /N appearance of image_1 is painted with",
        ),
    ],
    ids=["alpha", "area"],
)
def test_ppf_2345_image_button_check_rejects_acrobat_save(
    issue_pdf_directory,
    sample_template_with_image_field,
    image_samples,
    expectations,
    message,
):
    # Acrobat dropped the alpha channel and painted the icon inside the edges
    with open(os.path.join(issue_pdf_directory, "PPF-2345.pdf"), "rb") as f:
        stream = f.read()

    with pytest.raises(AssertionError, match=message):
        assert_image_button(
            stream,
            sample_template_with_image_field,
            "image_1",
            os.path.join(image_samples, "sample_png_image.png"),
            **{"area": PPF_2345_ICON_AREA, "keeps_alpha": False, **expectations},
        )


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            partial(with_flipped_images, color_space="/DeviceRGB", size=(1920, 1080)),
            "the image on page 1 has other pixels",
        ),
        (
            partial(with_flipped_images, color_space="/DeviceGray", size=(1920, 1080)),
            "the mask of the image on page 1 has other pixels",
        ),
        (
            partial(without_soft_masks, size=(1920, 1080)),
            "the image on page 1 has no soft mask",
        ),
        (
            partial(without_soft_masks, size=(190, 30)),
            "page 1 doesn't keep its drawing",
        ),
        (
            partial(with_page_content, number=1),
            "page 1 paints something other than images",
        ),
        (partial(with_page_content, number=2), "page 2 draws something else"),
        (
            partial(
                with_wrapped_contents,
                number=1,
                before=b"q 0 0 1 1 re W n\n",
                after=b"\nQ\n",
            ),
            "page 1 changes the graphics state before its drawing",
        ),
        (
            partial(with_reversed_contents, number=1),
            "page 1 changes the graphics state before its drawing",
        ),
        (
            partial(with_drawing_graphics_state, number=1, parameters={"/ca": 0.5}),
            "the image on page 1 is painted with /ca 0.5",
        ),
        (
            partial(with_optional_images, size=(1920, 1080), membership=hidden_group),
            "the image on page 1 is in optional content that is off by default",
        ),
        (
            partial(with_marked_drawing, number=1, membership=hidden_group),
            "the image on page 1 is in optional content that is off by default",
        ),
        (
            partial(with_registered_groups, number=1, shown=False),
            "page 1 changes which parts of its drawing are hidden",
        ),
    ],
    ids=[
        "flipped",
        "flipped-mask",
        "no-mask",
        "page-image-mask",
        "page-content",
        "other-page-content",
        "clipped-drawing",
        "underneath",
        "alpha",
        "hidden-image",
        "hidden-marked-content",
        "hidden-watermark",
    ],
)
def test_ppf_2345_drawn_image_check_rejects_edits(
    sample_template_with_image_field, image_samples, change, message
):
    # each edit of a fill with draw_on_page breaks something that the check
    # requires
    image = os.path.join(image_samples, "sample_png_image.png")
    obj = drawing_images(PdfWrapper(sample_template_with_image_field))
    stream = change(obj.fill({"image_1": image}).read())

    with pytest.raises(AssertionError, match=message):
        assert_drawn_image(stream, sample_template_with_image_field, "image_1", image)


@pytest.mark.parametrize(
    "change",
    [
        partial(
            with_appended_appearance,
            name="image_1",
            content=b"\n0 g 0 0 230.626 1 re f\n",
        ),
        partial(
            with_appearance_graphics_state,
            name="image_1",
            parameters={
                "/ca": 1,
                "/CA": 0,
                "/BM": pikepdf.Array([pikepdf.Name.Normal, pikepdf.Name.Multiply]),
                "/SMask": pikepdf.Name("/None"),
            },
        ),
        partial(with_optional_icon, name="image_1", membership=shown_group),
        partial(with_optional_icon, name="image_1", membership=any_on_membership),
    ],
    ids=["fill-beside", "opaque-state", "shown-group", "any-on"],
)
def test_ppf_2345_image_button_check_allows_visible_picture(
    issue_pdf_directory, sample_template_with_image_field, image_samples, change
):
    # a band filled along the bottom edge after the icon, as a border could
    # be, an opaque graphics state with a stroking alpha of 0, and optional
    # content that is visible by default all leave the picture visible
    with open(os.path.join(issue_pdf_directory, "PPF-2345.pdf"), "rb") as f:
        stream = change(f.read())

    assert_image_button(
        stream,
        sample_template_with_image_field,
        "image_1",
        os.path.join(image_samples, "sample_png_image.png"),
        PPF_2345_ICON_AREA,
        keeps_alpha=False,
    )


def test_ppf_2345_image_button_check_reads_each_pdf_by_its_own_objects(
    issue_pdf_directory, image_samples
):
    # the template, Acrobat's save, and the button store an indirect /MK/BG
    # as the same object, but the button's background is red; each PDF's
    # object is compared by its own
    image = os.path.join(image_samples, "sample_png_image.png")
    with open(os.path.join(issue_pdf_directory, "PPF-2345.pdf"), "rb") as f:
        reference = f.read()
    template = with_indirect_entry(reference, "image_1", "/BG", inside=("/MK",))
    red = with_indirect_entry(
        reference, "image_1", "/BG", pikepdf.Array([1, 0, 0]), inside=("/MK",)
    )
    numbers = []
    for stream in (template, red):
        with pikepdf.open(BytesIO(stream)) as pdf:
            numbers.append(get_field(pdf, "image_1").MK.BG.objgen)

    assert numbers[0] == numbers[1]
    assert_image_button(
        template, template, "image_1", image, PPF_2345_ICON_AREA, keeps_alpha=False
    )
    with pytest.raises(AssertionError, match="^image_1 changed /MK"):
        assert_image_button(
            red, template, "image_1", image, PPF_2345_ICON_AREA, keeps_alpha=False
        )


@pytest.mark.parametrize(
    "change",
    [
        partial(
            with_renamed_xobject,
            number=1,
            form="/wspe_X1",
            old="/wspe_X1",
            new="/New",
        ),
        partial(with_registered_groups, number=1, shown=True),
        with_unused_group,
    ],
    ids=["renamed-xobject", "registered-groups", "unused-group"],
)
def test_ppf_2345_image_checks_allow_equivalent_edits(
    issue_pdf_directory, sample_template_with_image_field, image_samples, change
):
    # a Form XObject that page 1 paints names the XObject that it paints
    # differently, the catalog registers the optional content groups of the
    # watermarks as on, or it registers a group that nothing belongs to as
    # off, each of which draws the same
    template = sample_template_with_image_field
    image = os.path.join(image_samples, "sample_png_image.png")
    with open(os.path.join(issue_pdf_directory, "PPF-2345.pdf"), "rb") as f:
        reference = change(f.read())
    drawn = change(drawing_images(PdfWrapper(template)).fill({"image_1": image}).read())

    assert_image_button(
        reference, template, "image_1", image, PPF_2345_ICON_AREA, keeps_alpha=False
    )
    assert_drawn_image(drawn, template, "image_1", image)


def test_ppf_2345_drawn_image_check_rejects_icon_area(
    sample_template_with_image_field, image_samples
):
    # a fill with draw_on_page draws over the whole rectangle, not the icon
    # area
    image = os.path.join(image_samples, "sample_png_image.png")
    obj = drawing_images(PdfWrapper(sample_template_with_image_field))
    obj.fill({"image_1": image})

    with pytest.raises(AssertionError, match="the image on page 1 is painted with"):
        assert_drawn_image(
            obj.read(),
            sample_template_with_image_field,
            "image_1",
            image,
            PPF_2345_ICON_AREA,
        )


# where the image buttons of image_button_templates paint a stretched icon,
# from the lower left corner of the widget: inside twice the border width,
# which is 1 when /BS doesn't give it, or in the whole widget for ImageSign,
# whose icon fits its full bounds (/IF/FB true)
PPF_2346_ICON_AREAS = {
    "acrobat": PPF_2345_ICON_AREA,
    "560": (0, 0, 159.101, 91.718),
    "created": (2, 2, 296, 146),
}
# where the Acrobat template's image button paints these images scaled to fit
# its icon area and centered in it
PPF_2346_FITTED_AREAS = {
    "sample_png_image.png": (2, 12.84, 226.626, 127.477),
    "sample_transparent_png.png": (2, 10.133, 226.626, 132.892),
}
# where it paints a stretched icon when the widget turns a quarter, in the
# widget's own frame
PPF_2346_TURNED_AREA = (2, 2, 149.158, 226.626)
# PNGs whose transparent pixels are marked by their color, by what each tests:
# rows of pixels from the top, the color, the bit depth, whether the PNG is
# interlaced, and the alpha of each pixel; each first pixel has the color, and
# a near pixel differs from it only in the low or only in the high byte of a
# 16-bit sample
PPF_2346_K = (32768, 0, 0)
PPF_2346_COLOR_KEYS = {
    "gray-1-bit": ([[1, 0]], 1, 1, False, [0, 255]),
    "gray-2-bit": ([[2, 0]], 2, 2, False, [0, 255]),
    "gray-4-bit": ([[9, 0]], 9, 4, False, [0, 255]),
    # bits beyond the bit depth, which a decoder masks off
    "gray-2-bit-key-high-bits": ([[2, 0]], 0x0102, 2, False, [0, 255]),
    "gray-8-bit": ([[128, 0]], 128, 8, False, [0, 255]),
    "gray-16-bit": ([[32768, 0]], 32768, 16, False, [0, 255]),
    "gray-16-bit-near-low": ([[32768, 32769]], 32768, 16, False, [0, 255]),
    "gray-16-bit-near-high": ([[32768, 33024]], 32768, 16, False, [0, 255]),
    "rgb-8-bit": ([[(255, 0, 0), (0, 0, 0)]], (255, 0, 0), 8, False, [0, 255]),
    "rgb-16-bit": ([[PPF_2346_K, (0, 0, 0)]], PPF_2346_K, 16, False, [0, 255]),
    "rgb-16-bit-near-low": (
        [[PPF_2346_K, (32769, 0, 0)]],
        PPF_2346_K,
        16,
        False,
        [0, 255],
    ),
    "rgb-16-bit-near-high": (
        [[PPF_2346_K, (32768, 256, 0)]],
        PPF_2346_K,
        16,
        False,
        [0, 255],
    ),
    "gray-2-bit-interlaced": (
        [[2, 1, 2], [1, 2, 1], [2, 1, 2]],
        2,
        2,
        True,
        [0, 255, 0, 255, 0, 255, 0, 255, 0],
    ),
    "rgb-16-bit-interlaced": (
        [
            [PPF_2346_K, (32769, 0, 0), PPF_2346_K],
            [(32768, 256, 0), PPF_2346_K, (0, 0, 0)],
            [PPF_2346_K, (0, 0, 0), PPF_2346_K],
        ],
        PPF_2346_K,
        16,
        True,
        [0, 255, 0, 255, 0, 255, 0, 255, 0],
    ),
}
# the appearance modes that writing a PDF can use
PPF_2346_MODES = [{}, {"need_appearances": True}, {"generate_appearance_streams": True}]


@pytest.mark.parametrize(
    ("template", "image", "preserve_aspect_ratio", "area"),
    [
        ("acrobat", "sample_png_image.png", False, PPF_2346_ICON_AREAS["acrobat"]),
        (
            "acrobat",
            "sample_transparent_png.png",
            False,
            PPF_2346_ICON_AREAS["acrobat"],
        ),
        ("acrobat", "sample_image.jpg", False, PPF_2346_ICON_AREAS["acrobat"]),
        ("acrobat", "small_icon.png", False, PPF_2346_ICON_AREAS["acrobat"]),
        ("560", "sample_png_image.png", False, PPF_2346_ICON_AREAS["560"]),
        ("created", "sample_png_image.png", False, PPF_2346_ICON_AREAS["created"]),
        # scaled to fit the icon area and centered in it
        (
            "acrobat",
            "sample_png_image.png",
            True,
            PPF_2346_FITTED_AREAS["sample_png_image.png"],
        ),
        (
            "acrobat",
            "sample_transparent_png.png",
            True,
            PPF_2346_FITTED_AREAS["sample_transparent_png.png"],
        ),
        pytest.param(
            "acrobat",
            "vertical_image.jpg",
            True,
            (58.231, 2, 114.165, 149.158),
            marks=pytest.mark.slow,
        ),
        ("acrobat", "small_icon.png", True, (40.734, 2, 149.158, 149.158)),
        ("560", "sample_png_image.png", True, (0, 1.112, 159.101, 89.494)),
        ("560", "small_icon.png", True, (33.692, 0, 91.718, 91.718)),
        ("created", "sample_png_image.png", True, (20.222, 2, 259.556, 146)),
    ],
    ids=[
        "acrobat-gradient",
        "acrobat-transparent",
        "acrobat-jpeg",
        "acrobat-small-icon",
        "560-gradient",
        "created-gradient",
        "acrobat-gradient-proportional",
        "acrobat-transparent-proportional",
        "acrobat-portrait-jpeg-proportional",
        "acrobat-small-icon-proportional",
        "560-gradient-proportional",
        "560-small-icon-proportional",
        "created-gradient-proportional",
    ],
)
def test_ppf_2346_image_button_shows_icon(
    image_button_templates,
    image_samples,
    template,
    image,
    preserve_aspect_ratio,
    area,
    assert_valid_appearances,
    assert_page_ownership,
):
    # the button keeps its fields, annotations and page drawings and gets an
    # icon that paints the image, upright, with a PNG's alpha channel as a
    # soft mask, and a normal appearance that invokes it in the icon area,
    # stretched or fitted; writing the PDF in each mode keeps them
    stream, name = image_button_templates[template]
    path = os.path.join(image_samples, image)
    filled = with_image_icons(stream, {name: path}, preserve_aspect_ratio)

    for each in [filled, *(PdfWrapper(filled, **o).read() for o in PPF_2346_MODES)]:
        assert_image_button(each, stream, name, path, area)
        assert_valid_appearances(each)
        assert_page_ownership(each)
    assert PdfWrapper(filled).data[name] is None


@pytest.mark.parametrize("start", ["acrobat", "pypdfform"])
def test_ppf_2346_image_button_replaces_icon(
    issue_pdf_directory, sample_template_with_image_field, image_samples, start
):
    # showing another image in a button that Acrobat or PyPDFForm gave an
    # icon replaces the icon and the appearance, so nothing of the first
    # image is left under the transparent pixels of the second, and the fit
    # follows the second; a stretched icon keeps the alignment that the
    # first, proportional icon got, which doesn't move a stretched icon
    template = sample_template_with_image_field
    first = os.path.join(image_samples, "sample_png_image.png")
    second = os.path.join(image_samples, "sample_transparent_png.png")
    if start == "acrobat":
        with open(os.path.join(issue_pdf_directory, "PPF-2345.pdf"), "rb") as f:
            filled = f.read()
        fit = {"/S": "/A"}
    else:
        filled = with_image_icons(template, {"image_1": first}, True)
        fit = {"/S": "/A", "/A": [0.5, 0.5]}
    replaced = with_image_icons(filled, {"image_1": second})

    assert_image_button(
        replaced, template, "image_1", second, PPF_2346_ICON_AREAS["acrobat"]
    )
    with pikepdf.open(BytesIO(replaced)) as pdf:
        assert dict(get_field(pdf, "image_1").MK.IF.items()) == fit


def test_ppf_2346_image_button_keeps_other_entries(
    image_button_templates, image_samples
):
    # the button keeps its chained Hide action, flags, rectangle and other
    # entries, including ones that PDF doesn't define, and the entries of its
    # appearance characteristics that don't describe the icon, and gets no
    # value
    stream, name = image_button_templates["560"]
    template = with_field_entry(stream, name, CUSTOM, "kept")
    template = with_field_entry(template, name, CUSTOM, "kept", inside=("/MK",))
    image = os.path.join(image_samples, "sample_png_image.png")
    filled = with_image_icons(template, {name: image})

    assert describe_widget_entries(filled, name, ("/AP", "/MK")) == (
        describe_widget_entries(template, name, ("/AP", "/MK"))
    )
    assert_image_button(filled, template, name, image, PPF_2346_ICON_AREAS["560"])
    with pikepdf.open(BytesIO(filled)) as pdf:
        widget = get_field(pdf, name)
        assert str(widget.A.Next.S) == "/Hide"
        assert str(widget.A.Next.T) == "LoadImage"
        assert widget.MK.TP == 1
        assert dict(widget.MK.IF.items()) == {"/FB": True, "/S": "/A"}


@pytest.mark.parametrize(
    "filled", [["image_1"], ["image_1", "image_2"]], ids=["one", "both"]
)
def test_ppf_2346_image_button_copies_shared_dictionaries(
    sample_template_with_image_field, image_samples, filled
):
    # two buttons share their appearance dictionary, their appearance
    # characteristics and the fit inside, which a proportional fit changes;
    # showing an image in one leaves the other as it was, and each button
    # that shows an image gets its own, once the PDFs it was built from are
    # closed, which keeps the appearance dictionary's entry that PDF doesn't
    # define
    template = with_shared_button(
        sample_template_with_image_field, "image_1", "image_2"
    )
    images = {
        "image_1": os.path.join(image_samples, "sample_png_image.png"),
        "image_2": os.path.join(image_samples, "sample_transparent_png.png"),
    }
    areas = {
        "image_1": PPF_2346_FITTED_AREAS["sample_png_image.png"],
        "image_2": PPF_2346_FITTED_AREAS["sample_transparent_png.png"],
    }
    stream = with_image_icons(
        template, {name: images[name] for name in filled}, preserve_aspect_ratio=True
    )
    gc.collect()

    for name in filled:
        assert_image_button(stream, template, name, images[name], areas[name])
    with pikepdf.open(BytesIO(stream)) as pdf:
        for name in ("image_1", "image_2"):
            assert str(get_field(pdf, name).AP.get(CUSTOM)) == "kept"
    if filled == ["image_1"]:
        assert describe_widget_entries(stream, "image_2") == (
            describe_widget_entries(template, "image_2")
        )


@pytest.mark.parametrize(
    ("preserve_aspect_ratio", "upright", "turned"),
    [
        (False, PPF_2346_ICON_AREAS["acrobat"], PPF_2346_TURNED_AREA),
        (
            True,
            PPF_2346_FITTED_AREAS["sample_png_image.png"],
            (2, 73.362, 149.158, 83.901),
        ),
    ],
    ids=["stretched", "proportional"],
)
@pytest.mark.parametrize("rotation", [90, 180, 270, -90, 45])
def test_ppf_2346_image_button_turns_with_widget(
    sample_template_with_image_field,
    image_samples,
    rotation,
    preserve_aspect_ratio,
    upright,
    turned,
):
    # the appearance turns the icon with the widget, /MK/R, so its area is
    # inside the widget in the widget's own frame, which is 153.158 points
    # wide when the widget turns a quarter; a rotation that isn't a multiple
    # of 90 leaves it upright
    template = with_field_entry(
        sample_template_with_image_field, "image_1", "/R", rotation, inside=("/MK",)
    )
    image = os.path.join(image_samples, "sample_png_image.png")
    filled = with_image_icons(template, {"image_1": image}, preserve_aspect_ratio)

    area = turned if rotation % 180 == 90 else upright
    assert_image_button(filled, template, "image_1", image, area)


def test_ppf_2346_image_button_check_rejects_unturned_icon(
    sample_template_with_image_field, image_samples
):
    # a widget that turns a quarter, with an appearance that doesn't
    template = sample_template_with_image_field
    image = os.path.join(image_samples, "sample_png_image.png")
    filled = with_image_icons(template, {"image_1": image})
    filled = with_field_entry(filled, "image_1", "/R", 90, inside=("/MK",))
    turned = with_field_entry(template, "image_1", "/R", 90, inside=("/MK",))

    with pytest.raises(AssertionError, match="the /N appearance of image_1 is painted"):
        assert_image_button(filled, turned, "image_1", image, PPF_2346_TURNED_AREA)


@pytest.mark.parametrize(
    ("style", "area", "edges", "border"),
    [
        (
            {"/S": pikepdf.Name.S, "/W": 3},
            (6, 6, 288, 138),
            None,
            [("w", [3]), ("re", [1.5, 1.5, 297, 147]), ("S", [])],
        ),
        (
            {"/S": pikepdf.Name.D},
            (2, 2, 296, 146),
            None,
            [("w", [1]), ("d", [[3], 0]), ("re", [0.5, 0.5, 299, 149]), ("S", [])],
        ),
        (
            {"/S": pikepdf.Name.D, "/D": [2, 1]},
            (2, 2, 296, 146),
            None,
            [("w", [1]), ("d", [[2, 1], 0]), ("re", [0.5, 0.5, 299, 149]), ("S", [])],
        ),
        (
            {"/S": pikepdf.Name.D, "/D": []},
            (2, 2, 296, 146),
            None,
            [("w", [1]), ("d", [[], 0]), ("re", [0.5, 0.5, 299, 149]), ("S", [])],
        ),
        (
            {"/S": pikepdf.Name.U, "/W": 2},
            (4, 4, 292, 142),
            None,
            [("w", [2]), ("m", [0, 1]), ("l", [300, 1]), ("S", [])],
        ),
        (
            {"/S": pikepdf.Name.B, "/W": 2},
            (8, 8, 284, 134),
            [
                ("g", [1]),
                ("m", [2, 2]),
                ("l", [2, 148]),
                ("l", [298, 148]),
                ("l", [296, 146]),
                ("l", [4, 146]),
                ("l", [4, 4]),
                ("f", []),
                ("rg", [0.75, 0.75, 0]),
                ("m", [298, 148]),
                ("l", [298, 2]),
                ("l", [2, 2]),
                ("l", [4, 4]),
                ("l", [296, 4]),
                ("l", [296, 146]),
                ("f", []),
            ],
            [("w", [2]), ("re", [1, 1, 298, 148]), ("S", [])],
        ),
        (
            {"/S": pikepdf.Name.I, "/W": 1},
            (4, 4, 292, 142),
            [
                ("g", [0.5]),
                ("m", [1, 1]),
                ("l", [1, 149]),
                ("l", [299, 149]),
                ("l", [298, 148]),
                ("l", [2, 148]),
                ("l", [2, 2]),
                ("f", []),
                ("g", [0.75]),
                ("m", [299, 149]),
                ("l", [299, 1]),
                ("l", [1, 1]),
                ("l", [2, 2]),
                ("l", [298, 2]),
                ("l", [298, 148]),
                ("f", []),
            ],
            [("w", [1]), ("re", [0.5, 0.5, 299, 149]), ("S", [])],
        ),
        ({"/S": pikepdf.Name.S, "/W": 0}, (0, 0, 300, 150), None, None),
    ],
    ids=[
        "solid",
        "dashed",
        "dash-pattern",
        "empty-dash-pattern",
        "underline",
        "beveled",
        "inset",
        "no-width",
    ],
)
def test_ppf_2346_image_button_paints_border(
    image_button_templates, image_samples, style, area, edges, border
):
    # the appearance fills the background, paints a lighter and a darker
    # edge inside a beveled or inset border, strokes the border in its style
    # inside the widget's edges, and then paints the icon inside twice the
    # border width, or four times for a beveled or inset one, as Acrobat's
    # imports into such borders did on #2349; the darker edge of a beveled
    # border is the yellow background less 0.25, as in Acrobat
    stream, name = image_button_templates["created"]
    template = with_field_entry(stream, name, "/BS", pikepdf.Dictionary(style))
    template = with_field_entry(template, name, "/BG", [1, 1, 0], inside=("/MK",))
    image = os.path.join(image_samples, "sample_png_image.png")
    filled = with_image_icons(template, {name: image})

    assert_image_button(filled, template, name, image, area)
    operations = get_appearance_operations(filled, name)
    background = [("q", []), ("rg", [1, 1, 0]), ("re", [0, 0, 300, 150]), ("f", [])]
    assert operations[:5] == [*background, ("Q", [])]
    if border is None:
        assert operations[5:7] == [("q", []), ("re", [0, 0, 300, 150])]
    else:
        painted = [("q", []), *edges, ("Q", [])] if edges else []
        painted += [("q", []), ("RG", [0.1, 0.1, 0.1]), *border, ("Q", [])]
        assert operations[5 : 5 + len(painted)] == painted


@pytest.mark.parametrize(
    ("background", "dark"),
    [
        ([0.5], ("g", [0.25])),
        ([0.1], ("g", [0])),
        ([0.2, 0.9, 0.5], ("rg", [0, 0.65, 0.25])),
        ([0, 0, 0, 0.2], ("g", [0.5])),
        (None, ("g", [0.5])),
    ],
    ids=["gray", "dark-gray", "rgb", "cmyk", "no-background"],
)
def test_ppf_2346_image_button_darkens_bevel(
    image_button_templates, image_samples, background, dark
):
    # the lower right edge of a beveled border is the gray or RGB background
    # less 0.25, as in Acrobat, but no darker than black, and gray without one
    stream, name = image_button_templates["created"]
    template = with_field_entry(
        stream, name, "/BS", pikepdf.Dictionary({"/S": pikepdf.Name.B})
    )
    if background is not None:
        template = with_field_entry(template, name, "/BG", background, inside=("/MK",))
    image = os.path.join(image_samples, "sample_png_image.png")
    filled = with_image_icons(template, {name: image})

    assert_image_button(filled, template, name, image, (4, 4, 292, 142))
    operations = get_appearance_operations(filled, name)
    fills = [each for each in operations if each[0] in ("g", "rg", "k")]
    assert fills[-2:] == [("g", [1]), dark]


@pytest.mark.parametrize(
    ("style", "height", "preserve_aspect_ratio", "area"),
    [
        (pikepdf.Name.B, 16, False, (4, 4, 92, 8)),
        (pikepdf.Name.I, 16, False, (4, 4, 92, 8)),
        (pikepdf.Name.B, 16, True, (42.889, 4, 14.222, 8)),
        (pikepdf.Name.I, 16, True, (42.889, 4, 14.222, 8)),
        (pikepdf.Name.B, 17, False, (8, 8, 84, 1)),
        (pikepdf.Name.I, 17, False, (8, 8, 84, 1)),
        (pikepdf.Name.B, 8, False, None),
    ],
    ids=[
        "beveled",
        "inset",
        "beveled-proportional",
        "inset-proportional",
        "beveled-with-room",
        "inset-with-room",
        "beveled-without-room",
    ],
)
def test_ppf_2346_image_button_in_small_widget(
    image_button_templates, image_samples, style, height, preserve_aspect_ratio, area
):
    # in a widget 100 points wide with a beveled or inset border 2 points
    # wide, too low for the padding inside the clip, the icon fills the clip,
    # as it would show inside a solid border; one point higher, it keeps the
    # padding; 8 points high leaves no room, so the appearance paints the
    # border, but no icon, as a solid border that leaves no icon area does
    stream, name = image_button_templates["created"]
    template = with_field_entry(stream, name, "/Rect", [100, 400, 200, 400 + height])
    template = with_field_entry(
        template, name, "/BS", pikepdf.Dictionary({"/S": style, "/W": 2})
    )
    image = os.path.join(image_samples, "sample_png_image.png")
    filled = with_image_icons(template, {name: image}, preserve_aspect_ratio)

    if area is None:
        operations = [each for each, _ in get_appearance_operations(filled, name)]
        assert "S" in operations
        assert "Do" not in operations
    else:
        assert_image_button(filled, template, name, image, area)


@pytest.mark.parametrize(
    ("fit", "preserve_aspect_ratio", "expected", "area"),
    [
        ({"/S": pikepdf.Name.A}, False, {"/S": "/A"}, PPF_2346_ICON_AREAS["acrobat"]),
        (
            {"/S": pikepdf.Name.A},
            True,
            {"/A": [0.5, 0.5]},
            PPF_2346_FITTED_AREAS["sample_png_image.png"],
        ),
        (
            {"/SW": pikepdf.Name.B, "/S": pikepdf.Name.P, "/A": [0, 0], "/FB": True},
            False,
            {"/S": "/A", "/A": [0, 0], "/FB": True},
            (0, 0, 230.626, 153.158),
        ),
        (
            {"/SW": pikepdf.Name.N, "/S": pikepdf.Name.A, "/A": [1, 1], "/FB": False},
            True,
            {"/FB": False, "/A": [0.5, 0.5]},
            PPF_2346_FITTED_AREAS["sample_png_image.png"],
        ),
    ],
    ids=["stretched", "proportional", "stretched-full-bounds", "proportional-inset"],
)
def test_ppf_2346_image_button_describes_fit(
    sample_template_with_image_field,
    image_samples,
    fit,
    preserve_aspect_ratio,
    expected,
    area,
):
    # the fit, /MK/IF, says that the icon always scales (/SW), stretched (/S
    # /A) or proportionally, the default, and centered (/A [0.5 0.5]), which
    # PDFium needs to center it when it draws the widget itself, and keeps
    # whether it fits the full bounds (/FB), which the appearance follows
    template = with_field_entry(
        sample_template_with_image_field,
        "image_1",
        "/IF",
        pikepdf.Dictionary(fit),
        inside=("/MK",),
    )
    image = os.path.join(image_samples, "sample_png_image.png")
    filled = with_image_icons(template, {"image_1": image}, preserve_aspect_ratio)

    assert_image_button(filled, template, "image_1", image, area)
    with pikepdf.open(BytesIO(filled)) as pdf:
        assert dict(get_field(pdf, "image_1").MK.IF.items()) == expected


def test_ppf_2346_image_button_drops_placeholder_states(
    image_button_templates, image_samples
):
    # the created field's normal, rollover and down appearances share one
    # stream, and it also has rollover and down icons; the button keeps only
    # the new normal appearance, without those icons, so hovering or pressing
    # it can't show the placeholder
    stream, name = image_button_templates["created"]
    template = with_icon_states(stream, name)
    image = os.path.join(image_samples, "sample_png_image.png")
    filled = with_image_icons(template, {name: image})

    assert_image_button(filled, template, name, image, PPF_2346_ICON_AREAS["created"])
    with (
        pikepdf.open(BytesIO(template)) as before,
        pikepdf.open(BytesIO(filled)) as pdf,
    ):
        original = get_field(before, name)
        widget = get_field(pdf, name)
        assert list(widget.AP.keys()) == ["/N"]
        assert "/RI" not in widget.MK
        assert "/IX" not in widget.MK
        assert original.AP.R.objgen == original.AP.N.objgen == original.AP.D.objgen


def test_ppf_2346_image_button_check_rejects_placeholder_icons(
    image_button_templates, image_samples
):
    # rollover and down icons that paint a gray box, as a placeholder does
    stream, name = image_button_templates["created"]
    image = os.path.join(image_samples, "sample_png_image.png")
    filled = with_icon_states(with_image_icons(stream, {name: image}), name)

    with pytest.raises(AssertionError, match="the /RI icon of photo isn't the icon"):
        assert_image_button(filled, stream, name, image, PPF_2346_ICON_AREAS["created"])


@pytest.mark.parametrize(
    ("key", "value", "inside", "area", "operations"),
    [
        # a negative border width reads as 0, so the icon fills the widget
        ("/W", -1, ("/BS",), (0, 0, 300, 150), [("re", [0, 0, 300, 150])]),
        # a width that isn't a number reads as the default, 1
        ("/W", True, ("/BS",), PPF_2346_ICON_AREAS["created"], [("w", [1])]),
        # an invalid dash pattern reads as the default
        ("/D", [-1], ("/BS",), PPF_2346_ICON_AREAS["created"], [("d", [[3], 0])]),
        ("/D", [0, 0], ("/BS",), PPF_2346_ICON_AREAS["created"], [("d", [[3], 0])]),
        (
            "/D",
            [pikepdf.Name.Dash],
            ("/BS",),
            PPF_2346_ICON_AREAS["created"],
            [("d", [[3], 0])],
        ),
        # a color of two components, or of names, is no color
        (
            "/BC",
            [0, 1],
            ("/MK",),
            PPF_2346_ICON_AREAS["created"],
            [("re", [1, 1, 298, 148])],
        ),
        (
            "/BC",
            [pikepdf.Name.Red],
            ("/MK",),
            PPF_2346_ICON_AREAS["created"],
            [("re", [1, 1, 298, 148])],
        ),
        # a border so wide that no icon area is left paints no icon
        ("/W", 40, ("/BS",), None, [("w", [40])]),
    ],
    ids=[
        "negative-width",
        "boolean-width",
        "negative-dash",
        "zero-dash",
        "name-dash",
        "two-component-color",
        "name-color",
        "no-icon-area",
    ],
)
def test_ppf_2346_image_button_reads_invalid_entries(
    image_button_templates, image_samples, key, value, inside, area, operations
):
    # the created field gets a dashed border of these entries; invalid ones
    # read as their defaults or as none, and the appearance is still complete
    stream, name = image_button_templates["created"]
    template = with_field_entry(stream, name, "/S", pikepdf.Name.D, inside=("/BS",))
    template = with_field_entry(template, name, key, value, inside=inside)
    image = os.path.join(image_samples, "sample_png_image.png")
    filled = with_image_icons(template, {name: image})

    written = get_appearance_operations(filled, name)
    assert all(each in written for each in operations)
    if area is None:
        assert ("Do", ["/FRM"]) not in written
        with pikepdf.open(BytesIO(filled)) as pdf:
            assert get_field(pdf, name).MK.I.Subtype == pikepdf.Name.Form
    else:
        assert_image_button(filled, template, name, image, area)


def test_ppf_2346_image_button_without_rectangle(image_button_templates, image_samples):
    # a widget without a rectangle gets an empty appearance that paints no
    # icon
    stream, name = image_button_templates["created"]

    def change(pdf):
        del get_field(pdf, name).Rect

    template = edit_pdf(stream, change)
    image = os.path.join(image_samples, "sample_png_image.png")
    filled = with_image_icons(template, {name: image})

    with pikepdf.open(BytesIO(filled)) as pdf:
        appearance = get_field(pdf, name).AP.N
        assert [float(each) for each in appearance.BBox] == [0, 0, 0, 0]
    assert ("Do", ["/FRM"]) not in get_appearance_operations(filled, name)


@pytest.mark.parametrize(
    ("rows", "key", "depth", "interlace", "alpha"),
    list(PPF_2346_COLOR_KEYS.values()),
    ids=list(PPF_2346_COLOR_KEYS),
)
def test_ppf_2346_image_button_keeps_color_key_transparency(
    image_button_templates, rows, key, depth, interlace, alpha
):
    # a grayscale or RGB PNG whose transparent pixels are marked by their
    # color, without an alpha channel, gets a soft mask that hides exactly the
    # pixels whose samples, at the PNG's own bit depth, are the color's, so
    # the background shows through them; Pillow reduces some of these samples
    # before it compares them, so the mask is given here
    template, name = image_button_templates["created"]
    image = color_key_png(rows, key, depth, interlace)
    filled = with_image_icons(template, {name: image})

    assert_image_button(
        filled,
        template,
        name,
        image,
        PPF_2346_ICON_AREAS["created"],
        alpha=bytes(alpha),
    )


def test_ppf_2346_image_button_keeps_palette_transparency(image_button_templates):
    # a palette PNG whose first entry is transparent gets a soft mask that
    # hides the pixel of that entry
    template, name = image_button_templates["created"]
    image = palette_key_png()
    filled = with_image_icons(template, {name: image})

    assert_image_button(
        filled,
        template,
        name,
        image,
        PPF_2346_ICON_AREAS["created"],
        alpha=bytes([0, 255]),
    )


@pytest.mark.parametrize(
    "style",
    [{"/S": pikepdf.Name.S, "/W": 3}, {"/S": pikepdf.Name.B, "/W": 3}],
    ids=["solid", "beveled"],
)
def test_ppf_2346_image_button_keeps_border_over_full_bounds(
    image_button_templates, image_samples, style
):
    # an icon that fits the full bounds (/IF/FB true) fills the whole widget,
    # and the appearance paints the border over it, so the border stays
    # visible; the check measures only the solid border, which strokes, and
    # not the beveled edges, which fill paths over the picture
    stream, name = image_button_templates["created"]
    template = with_field_entry(stream, name, "/BS", pikepdf.Dictionary(style))
    template = with_field_entry(template, name, "/BC", [0, 0, 1], inside=("/MK",))
    template = with_field_entry(template, name, "/FB", True, inside=("/MK", "/IF"))
    image = os.path.join(image_samples, "sample_png_image.png")
    filled = with_image_icons(template, {name: image})

    operations = get_appearance_operations(filled, name)
    painted = operations.index(("Do", ["/FRM"]))
    assert operations.index(("RG", [0, 0, 1])) > painted
    assert ("re", [1.5, 1.5, 297, 147]) in operations[painted:]
    if style["/S"] == pikepdf.Name.S:
        assert_image_button(filled, template, name, image, (0, 0, 300, 150))


@pytest.mark.parametrize("precision", [8, 1])
def test_ppf_2346_image_button_ignores_decimal_context(
    sample_template_with_image_field, image_samples, precision
):
    # a lower decimal precision that the caller sets doesn't change the
    # numbers that the icon and the appearance write
    template = sample_template_with_image_field
    image = os.path.join(image_samples, "sample_png_image.png")
    with localcontext() as context:
        context.prec = precision
        filled = with_image_icons(template, {"image_1": image})

    assert filled == with_image_icons(template, {"image_1": image})
    assert_image_button(
        filled, template, "image_1", image, PPF_2346_ICON_AREAS["acrobat"]
    )


@pytest.mark.parametrize("draw_on_page", [False, True], ids=["button", "page"])
@pytest.mark.parametrize(
    ("rows", "key", "depth", "interlace", "alpha"),
    list(PPF_2346_COLOR_KEYS.values()),
    ids=list(PPF_2346_COLOR_KEYS),
)
def test_ppf_2360_fill_keeps_color_key_transparency(
    sample_template_with_image_field, rows, key, depth, interlace, alpha, draw_on_page
):
    # filling image_1 with a grayscale or RGB PNG whose transparent pixels are
    # marked by their color, without an alpha channel, shows it in the button,
    # or with draw_on_page draws it, with a soft mask that hides exactly the
    # pixels whose samples, at the PNG's own bit depth, are the color's, so
    # what is under them shows through; Pillow reduces some of these samples
    # before it compares them, so the mask is given here
    template = sample_template_with_image_field
    image = color_key_png(rows, key, depth, interlace)
    obj = PdfWrapper(template)
    obj.widgets["image_1"].draw_on_page = draw_on_page
    stream = obj.fill({"image_1": image}).read()

    if draw_on_page:
        assert_drawn_image(stream, template, "image_1", image, alpha=bytes(alpha))
    else:
        assert_image_button(
            stream,
            template,
            "image_1",
            image,
            PPF_2345_ICON_AREA,
            alpha=bytes(alpha),
        )


# the cases of PPF_2346_COLOR_KEYS that the issue reports
@pytest.mark.parametrize("case", ["rgb-8-bit", "gray-8-bit"])
def test_ppf_2360_signature_keeps_color_key_transparency(pdf_samples, case):
    # filling a signature with such a PNG draws it with the same soft mask; a
    # signature keeps the 2 x 1 PNG's aspect ratio, so it is centered in the
    # 212 x 77 widget
    with open(
        os.path.join(pdf_samples, "signature", "sample_template_with_signature.pdf"),
        "rb",
    ) as f:
        template = f.read()
    rows, key, depth, interlace, alpha = PPF_2346_COLOR_KEYS[case]
    image = color_key_png(rows, key, depth, interlace)
    pdf = PdfWrapper(template)
    pdf.widgets["signature"].draw_on_page = True
    stream = pdf.fill({"signature": image}).read()

    assert_drawn_image(
        stream, template, "signature", image, (29, 0, 154, 77), bytes(alpha)
    )


@pytest.mark.parametrize("rotation", [0, 180])
@pytest.mark.parametrize(
    ("rows", "key", "depth", "interlace", "alpha"),
    list(PPF_2346_COLOR_KEYS.values()),
    ids=list(PPF_2346_COLOR_KEYS),
)
def test_ppf_2360_draw_keeps_color_key_transparency(
    sample_template_with_image_field, rows, key, depth, interlace, alpha, rotation
):
    # drawing such a PNG on a page, upright or turned half a turn, draws it
    # with the same soft mask and leaves the fields alone; turning the PNG
    # saves it again, which must not match the color against the samples
    # that Pillow reduced, and reverses its pixels and its mask
    template = sample_template_with_image_field
    image = color_key_png(rows, key, depth, interlace)
    stream = (
        PdfWrapper(template)
        .draw([RawElements.RawImage(image, 1, 100, 100, 200, 100, rotation=rotation)])
        .read()
    )
    if rotation:
        rows, alpha = [row[::-1] for row in reversed(rows)], alpha[::-1]
    turned = color_key_png(rows, key, depth, interlace)

    assert_drawn_raw_images(
        stream, template, 1, [((100, 100, 200, 100), turned, bytes(alpha))]
    )


def test_ppf_2360_draw_keeps_each_mask_size(sample_template_with_image_field):
    # images whose alpha samples are the same, 00 ff, but whose sizes aren't
    # each get a soft mask of their own size: a 2 x 1 PNG whose transparent
    # color is its left pixel, then two 1 x 2 RGBA PNGs whose top pixel is
    # transparent, which share a mask; each image has other color samples, so
    # only the masks are shared
    template = sample_template_with_image_field
    rows, key, depth, interlace, _ = PPF_2346_COLOR_KEYS["rgb-8-bit"]
    drawings = [
        ((100, 100, 200, 100), color_key_png(rows, key, depth, interlace), None),
        (
            (100, 300, 100, 200),
            pixels_png([[(0, 255, 0, 0)], [(0, 0, 255, 255)]]),
            None,
        ),
        (
            (300, 300, 100, 200),
            pixels_png([[(255, 0, 0, 0)], [(255, 255, 255, 255)]]),
            None,
        ),
    ]
    stream = (
        PdfWrapper(template)
        .draw([RawElements.RawImage(image, 1, *box) for box, image, _ in drawings])
        .read()
    )

    assert_drawn_raw_images(stream, template, 1, drawings)
    images = get_page_images(stream)
    assert [each[:2] for each in images] == [(1, 2), (1, 2), (2, 1)]
    assert images[0][3] == images[1][3] != images[2][3]


@pytest.mark.parametrize(("limit", "drawn"), [(7, False), (8, True)])
@pytest.mark.parametrize("how", ["fill", "fill-button", "draw", "draw-rotated"])
@pytest.mark.parametrize("alpha", [False, True], ids=["color-key", "rgba"])
def test_ppf_2360_keeps_reportlab_image_size_limit(
    sample_template_with_image_field, alpha, how, limit, drawn
):
    # a size limit set with ImageReader.set_max_image_size applies to a PNG
    # whose transparent pixels are marked by their color as it applies to
    # one with an alpha channel: the 2 x 1 PNG, read as RGBA, takes 8 bytes,
    # so a limit of 7 bytes refuses it, also when it isn't cached yet
    template = sample_template_with_image_field
    if alpha:
        image = pixels_png([[(255, 0, 0, 0), (0, 0, 0, 255)]])
    else:
        rows, key, depth, interlace, _ = PPF_2346_COLOR_KEYS["rgb-8-bit"]
        image = color_key_png(rows, key, depth, interlace)
    obj = PdfWrapper(template)
    obj.widgets["image_1"].draw_on_page = how == "fill"
    if how.startswith("fill"):
        draw = partial(obj.fill, {"image_1": image})
    else:
        rotation = 180 if how == "draw-rotated" else 0
        raw = RawElements.RawImage(image, 1, 100, 100, 200, 100, rotation=rotation)
        draw = partial(obj.draw, [raw])

    CacheControl.clear()
    ImageReader.set_max_image_size(limit)
    try:
        if drawn:
            stream = draw().read()
            if how == "fill-button":
                images = get_icon_images(stream, "image_1")
            else:
                images = get_page_images(stream)
            assert [each[:2] for each in images] == [(2, 1)]
        else:
            with pytest.raises(MemoryError, match="image would use 8 > 7 bytes"):
                draw()
    finally:
        ImageReader.set_max_image_size()


@pytest.mark.parametrize("mask_first", [True, False], ids=["mask-first", "image-first"])
def test_ppf_2360_draw_keeps_images_apart_from_masks(
    sample_template_with_image_field, mask_first
):
    # the soft mask of a 4 x 1 PNG whose transparent color is black, 00 00 00
    # ff, has the samples of an opaque black 1 x 1 RGBA PNG, color and alpha;
    # in either order, each draws its own pixels and mask, so the 1 x 1 PNG is
    # an opaque black pixel, not the mask
    template = sample_template_with_image_field
    drawings = [
        ((100, 100, 200, 50), color_key_png([[0, 0, 0, 255]], 0, 8), None),
        ((100, 300, 50, 50), pixels_png([[(0, 0, 0, 255)]]), None),
    ]
    if not mask_first:
        drawings.reverse()
    stream = (
        PdfWrapper(template)
        .draw([RawElements.RawImage(image, 1, *box) for box, image, _ in drawings])
        .read()
    )

    assert_drawn_raw_images(stream, template, 1, drawings)


@pytest.mark.parametrize(
    "pixels",
    [[(255, 0, 0), (0, 0, 0)], [(255, 0, 0, 0), (0, 0, 0, 255)]],
    ids=["rgb", "rgba"],
)
def test_ppf_2363_draw_keeps_image_sizes(template_stream, pixels):
    # a 2 x 1 and two 1 x 2 images of the same pixels, red then black, each
    # draw in their own shape, and the two 1 x 2 images share an image
    wide, tall = pixels_png([pixels]), pixels_png([[each] for each in pixels])
    drawings = [
        ((100, 100, 200, 100), wide, None),
        ((400, 100, 100, 200), tall, None),
        ((300, 400, 100, 200), tall, None),
    ]
    stream = (
        PdfWrapper(template_stream)
        .draw([RawElements.RawImage(image, 1, *box) for box, image, _ in drawings])
        .read()
    )

    assert_drawn_raw_images(stream, template_stream, 1, drawings)
    assert [each[:2] for each in get_page_images(stream)] == [(1, 2), (2, 1)]


def test_ppf_2363_fill_keeps_image_sizes(template_stream):
    # two image fields on one page filled with a 2 x 1 and a 1 x 2 image of
    # the same pixels, red then black, draw each in its own shape
    pixels = [(255, 0, 0), (0, 0, 0)]
    form = PdfWrapper(template_stream).bulk_create_fields(
        [
            Fields.ImageField(
                name="wide", page_number=1, x=100, y=100, width=200, height=100
            ),
            Fields.ImageField(
                name="tall", page_number=1, x=400, y=100, width=100, height=200
            ),
        ]
    )
    stream = (
        drawing_images(PdfWrapper(form.read()))
        .fill(
            {
                "wide": pixels_png([pixels]),
                "tall": pixels_png([[each] for each in pixels]),
            }
        )
        .read()
    )

    samples = bytes.fromhex("ff0000000000")
    images = [each[:3] for each in get_page_images(stream)]
    assert images == [(1, 2, samples), (2, 1, samples)]


# the shades of #2361's 16-bit grayscale PNG, white, 3/4, 1/2, 1/4 and black,
# with 1/256 before black, as 8 bits keep them
PPF_2361_SHADES = [255, 192, 128, 64, 1, 0]
# grayscale images of these shades that Pillow reads as 16-bit ones, by what
# each tests; each shade is the top 8 bits of its sample, and the sample of
# 1/256 has all its lower bits set, so it is 2 if they are rounded
PPF_2361_IMAGES = {
    "png": samples_png([[65535, 49152, 32768, 16384, 511, 0]], 16),
    "tiff-big-endian": gray_tiff(
        [[65535, 49152, 32768, 16384, 511, 0]], 16, big_endian=True
    ),
    # Pillow reads it as a 16-bit image without scaling its samples
    "tiff-12-bit": gray_tiff([[4095, 3072, 2048, 1024, 31, 0]], 12),
    # Pillow reads it without inverting its samples; each shade is the top 8
    # bits of its sample inverted
    "tiff-white-is-zero": gray_tiff(
        [[0, 16383, 32767, 49151, 65024, 65535]], 16, white_is_zero=True
    ),
}


@pytest.mark.parametrize("draw_on_page", [False, True], ids=["button", "page"])
@pytest.mark.parametrize(
    "image", list(PPF_2361_IMAGES.values()), ids=list(PPF_2361_IMAGES)
)
def test_ppf_2361_fill_keeps_gray_shades(
    sample_template_with_image_field, image, draw_on_page
):
    # filling image_1 with such an image shows it in the button, or with
    # draw_on_page draws it, as the 8-bit grayscale PNG of its shades,
    # instead of drawing every sample of 256 or more white
    template = sample_template_with_image_field
    shades = samples_png([PPF_2361_SHADES], 8)

    def fill(value):
        obj = PdfWrapper(template)
        obj.widgets["image_1"].draw_on_page = draw_on_page
        return obj.fill({"image_1": value}).read()

    stream = fill(image)
    if draw_on_page:
        assert_drawn_image(stream, template, "image_1", shades)
    else:
        assert_image_button(stream, template, "image_1", shades, PPF_2345_ICON_AREA)
    assert stream == fill(shades)


def test_ppf_2361_fill_keeps_white_is_zero_tiff_shades(
    sample_template_with_image_field,
):
    # filling image_1 with a 16-bit TIFF whose 0 is white, with draw_on_page,
    # draws the shades that libtiff's tiff2rgba gives it, so a sample of only
    # a low byte is white, as it is at 8 bits
    template = sample_template_with_image_field
    image = gray_tiff([[0, 255, 16384, 32768, 49152, 65535]], 16, white_is_zero=True)
    stream = drawing_images(PdfWrapper(template)).fill({"image_1": image}).read()

    assert_drawn_image(
        stream, template, "image_1", samples_png([[255, 255, 191, 127, 63, 0]], 8)
    )


def test_ppf_2361_signature_keeps_gray_shades(pdf_samples):
    # filling a signature with #2361's PNG draws the same shades; a signature
    # keeps the 6 x 1 PNG's aspect ratio, so it fills the width of the 212 x
    # 77 widget and is centered in its height
    with open(
        os.path.join(pdf_samples, "signature", "sample_template_with_signature.pdf"),
        "rb",
    ) as f:
        template = f.read()
    pdf = PdfWrapper(template)
    pdf.widgets["signature"].draw_on_page = True
    stream = pdf.fill({"signature": PPF_2361_IMAGES["png"]}).read()

    assert_drawn_image(
        stream,
        template,
        "signature",
        samples_png([PPF_2361_SHADES], 8),
        (0, (77 - 212 / 6) / 2, 212, 212 / 6),
    )


@pytest.mark.parametrize("rotation", [0, 180])
@pytest.mark.parametrize(
    "image", list(PPF_2361_IMAGES.values()), ids=list(PPF_2361_IMAGES)
)
def test_ppf_2361_draw_keeps_gray_shades(
    sample_template_with_image_field, image, rotation
):
    # drawing such an image on a page, upright or turned half a turn, draws
    # the same shades, reversed when turned, and leaves the fields alone;
    # turning the image saves it again, which must not save a 12-bit TIFF's
    # samples as 16-bit ones
    template = sample_template_with_image_field
    stream = (
        PdfWrapper(template)
        .draw([RawElements.RawImage(image, 1, 100, 100, 200, 100, rotation=rotation)])
        .read()
    )
    shades = PPF_2361_SHADES[::-1] if rotation else PPF_2361_SHADES

    assert_drawn_raw_images(
        stream, template, 1, [((100, 100, 200, 100), samples_png([shades], 8), None)]
    )


@pytest.mark.parametrize(
    "image", list(PPF_2361_IMAGES.values()), ids=list(PPF_2361_IMAGES)
)
def test_ppf_2361_image_button_keeps_gray_shades(image_button_templates, image):
    # the icon of an image button that shows such an image paints the same
    # shades
    template, name = image_button_templates["created"]
    filled = with_image_icons(template, {name: image})

    assert_image_button(
        filled,
        template,
        name,
        samples_png([PPF_2361_SHADES], 8),
        PPF_2346_ICON_AREAS["created"],
    )


@pytest.mark.parametrize(("limit", "drawn"), [(5, False), (6, True)])
@pytest.mark.parametrize("how", ["fill", "fill-button", "draw", "draw-rotated"])
def test_ppf_2361_keeps_reportlab_image_size_limit(
    sample_template_with_image_field, how, limit, drawn
):
    # a size limit set with ImageReader.set_max_image_size applies to #2361's
    # PNG as to the 8-bit grayscale image it is drawn as: the 6 x 1 image
    # takes 6 bytes, so a limit of 5 bytes refuses it, also when it isn't
    # cached yet
    template = sample_template_with_image_field
    image = PPF_2361_IMAGES["png"]
    obj = PdfWrapper(template)
    obj.widgets["image_1"].draw_on_page = how == "fill"
    if how.startswith("fill"):
        draw = partial(obj.fill, {"image_1": image})
    else:
        rotation = 180 if how == "draw-rotated" else 0
        raw = RawElements.RawImage(image, 1, 100, 100, 200, 100, rotation=rotation)
        draw = partial(obj.draw, [raw])

    CacheControl.clear()
    ImageReader.set_max_image_size(limit)
    try:
        if drawn:
            stream = draw().read()
            if how == "fill-button":
                images = get_icon_images(stream, "image_1")
            else:
                images = get_page_images(stream)
            assert [each[:2] for each in images] == [(6, 1)]
        else:
            with pytest.raises(MemoryError, match="image would use 6 > 5 bytes"):
                draw()
    finally:
        ImageReader.set_max_image_size()


def test_ppf_2361_drawn_image_check_rejects_gray_pixels(
    sample_template_with_image_field,
):
    # the check of a drawn image fails for gray pixels where the image file's
    # are in color, also when their red samples are the same
    template = sample_template_with_image_field
    shades = samples_png([PPF_2361_SHADES], 8)
    stream = drawing_images(PdfWrapper(template)).fill({"image_1": shades}).read()
    colored = pixels_png([[(each, 0, 0) for each in PPF_2361_SHADES]])

    with pytest.raises(AssertionError, match="the image on page 1 has gray pixels"):
        assert_drawn_image(stream, template, "image_1", colored)


def test_ppf_2347_issue_example(sample_template_with_image_field, image_samples):
    # the example of #2347, with sample_image.jpg for the issue's larger
    # portrait JPEG: filling keeps the button, also after reopening the PDF,
    # and draw_on_page draws the next image and removes it
    png = os.path.join(image_samples, "sample_png_image.png")
    pdf = PdfWrapper(sample_template_with_image_field)
    button = pdf.widgets["image_1"]
    pdf.fill({"image_1": png})
    assert pdf.widgets["image_1"] is button
    reopened = PdfWrapper(pdf.read())
    assert "image_1" in reopened.widgets
    reopened.fill({"image_1": os.path.join(image_samples, "sample_image.jpg")})
    assert "image_1" in reopened.widgets

    reopened.widgets["image_1"].draw_on_page = True
    reopened.fill({"image_1": png})
    assert "image_1" not in PdfWrapper(reopened.read()).widgets


@pytest.mark.parametrize(
    "options",
    PPF_2346_MODES,
    ids=["default", "need-appearances", "generate-appearance-streams"],
)
def test_ppf_2347_fill_keeps_button_as_acrobat(
    issue_pdf_directory, sample_template_with_image_field, image_samples, options
):
    # filling image_1 with the PNG keeps the button as Acrobat's import did:
    # the same fields and annotations, the import action, an icon that the
    # normal appearance invokes in the same area, and no value; unlike
    # Acrobat, it keeps the PNG's alpha channel as a soft mask
    template = sample_template_with_image_field
    image = os.path.join(image_samples, "sample_png_image.png")
    with open(os.path.join(issue_pdf_directory, "PPF-2345.pdf"), "rb") as f:
        reference = f.read()

    stream = PdfWrapper(template, **options).fill({"image_1": image}).read()

    assert_image_button(stream, template, "image_1", image, PPF_2345_ICON_AREA)
    for each in (reference, stream):
        reader = PdfReader(BytesIO(each))
        assert len(reader.root_object["/AcroForm"]["/Fields"]) == 7
        assert len(reader.pages[0]["/Annots"]) == 4
        assert PdfWrapper(each).data["image_1"] is None
    assert (
        find_widget(stream, "image_1")["/A"] == find_widget(reference, "image_1")["/A"]
    )


@pytest.mark.parametrize(
    "options",
    PPF_2346_MODES,
    ids=["default", "need-appearances", "generate-appearance-streams"],
)
def test_ppf_2347_fill_replaces_acrobat_icon(
    issue_pdf_directory, sample_template_with_image_field, image_samples, options
):
    # filling the button that Acrobat gave the gradient replaces its icon
    with open(os.path.join(issue_pdf_directory, "PPF-2345.pdf"), "rb") as f:
        reference = f.read()
    image = os.path.join(image_samples, "sample_transparent_png.png")

    stream = PdfWrapper(reference, **options).fill({"image_1": image}).read()

    assert_image_button(
        stream, sample_template_with_image_field, "image_1", image, PPF_2345_ICON_AREA
    )


def test_ppf_2348_issue_example(sample_template_with_image_field, image_samples):
    # the example of #2348: merging page 1 of the filled form with itself
    # names the second copy of image_1 image_1-1, and both show the gradient
    template = sample_template_with_image_field
    image = os.path.join(image_samples, "sample_png_image.png")
    original = PdfWrapper(template)
    original.fill({"image_1": image})
    page = original.pages[0]
    merged = PdfArray([page, page]).merge().pdf

    assert list(merged.widgets) == [
        "test",
        "check",
        "image_1",
        "test-1",
        "check-1",
        "image_1-1",
    ]
    blank = PdfArray([PdfWrapper(template).pages[0]] * 2).merge().pdf.read()
    for key in ("image_1", "image_1-1"):
        assert_image_button(merged.read(), blank, key, image, PPF_2345_ICON_AREA)


# the edits of #2348 in order, each on the PDF of the one before, and the full
# names of the copies of image_1 after it; extraction comes first, so that
# the original is the source of the copies
PPF_2348_EDITS = [
    (lambda pdf: pdf.pages[0], ["image_1"]),
    (
        lambda pdf: pdf.update_widget_key(
            "image_1", "photo"
        ).commit_widget_key_updates(),
        ["photo"],
    ),
    (lambda pdf: PdfArray([pdf, pdf]).merge().pdf, ["photo", "photo-1"]),
]


@pytest.mark.parametrize("source", ["pypdfform", "acrobat"])
def test_ppf_2348_edits_keep_icons(
    issue_pdf_directory,
    sample_template_with_image_field,
    image_samples,
    source,
    assert_page_ownership,
    assert_valid_appearances,
):
    # the gradient that PyPDFForm or Acrobat shows in image_1, which Acrobat
    # stores without a soft mask, stays in each copy through extracting page
    # 1, renaming the field and merging the page with itself, reopening after
    # each; refilling one copy with another image changes only that copy, and
    # removing it leaves no image on its page; the original keeps the gradient
    template = sample_template_with_image_field
    gradient = os.path.join(image_samples, "sample_png_image.png")
    image = os.path.join(image_samples, "sample_transparent_png.png")
    keeps_alpha = source == "pypdfform"
    if keeps_alpha:
        original = PdfWrapper(template).fill({"image_1": gradient})
    else:
        original = PdfWrapper(os.path.join(issue_pdf_directory, "PPF-2345.pdf"))
    before = original.read()
    (action,) = [each["/A"] for each in describe_widget_entries(before, "image_1")]
    pdf, blank = original, PdfWrapper(template)

    for edit, names in PPF_2348_EDITS:
        stream, blank_stream = edit(pdf).read(), edit(blank).read()
        for name in names:
            assert_image_button(
                stream, blank_stream, name, gradient, PPF_2345_ICON_AREA, keeps_alpha
            )
            # the import action is the original's, not only the blank copy's
            assert [each["/A"] for each in describe_widget_entries(stream, name)] == [
                action
            ]
        assert_page_ownership(stream)
        assert_valid_appearances(stream)
        pdf, blank = PdfWrapper(stream), PdfWrapper(blank_stream)

    copies = blank.read()
    refilled = pdf.fill({"photo-1": image}).read()
    assert_image_button(refilled, copies, "photo-1", image, PPF_2345_ICON_AREA)
    assert_image_button(
        refilled, copies, "photo", gradient, PPF_2345_ICON_AREA, keeps_alpha
    )
    assert_page_ownership(refilled)
    removed = PdfWrapper(refilled).remove_fields(["photo-1"]).read()
    # the pages draw what the blank copies draw, so page 2 draws no image
    assert_image_button(
        removed,
        blank.remove_fields(["photo-1"]).read(),
        "photo",
        gradient,
        PPF_2345_ICON_AREA,
        keeps_alpha,
    )
    assert get_page_images(removed, 2) == []
    assert "photo-1" not in PdfWrapper(removed).widgets
    assert_page_ownership(removed)
    assert original.read() == before
    assert_image_button(
        before, template, "image_1", gradient, PPF_2345_ICON_AREA, keeps_alpha
    )


@pytest.mark.parametrize("copy", ["extract", "merge"])
def test_ppf_2348_copies_keep_action_targets(
    issue_pdf_directory, image_samples, copy, assert_page_ownership
):
    # ImageSign in 560.pdf hides LoadImage after importing an icon; each copy
    # of the filled button shows the image and hides the LoadImage of its own
    # copy, and refilling the last copy changes only its icon
    with open(os.path.join(issue_pdf_directory, "560.pdf"), "rb") as f:
        template = f.read()
    image = os.path.join(image_samples, "sample_image.jpg")
    other = os.path.join(image_samples, "small_icon.png")
    area = PPF_2346_ICON_AREAS["560"]
    filled = PdfWrapper(template).fill({"ImageSign": image})
    if copy == "extract":
        result, blank = filled.pages[0], PdfWrapper(template).pages[0]
        targets = {"ImageSign": "LoadImage"}
    else:
        result = PdfArray([filled, filled]).merge().pdf
        blank = PdfArray([PdfWrapper(template)] * 2).merge().pdf
        targets = {"ImageSign": "LoadImage", "ImageSign-1": "LoadImage-1"}
    stream, blank_stream = result.read(), blank.read()

    for name, target in targets.items():
        assert_image_button(stream, blank_stream, name, image, area)
        assert find_widget(stream, name)["/A"]["/Next"]["/T"] == target
    assert_page_ownership(stream)
    *kept, last = targets
    refilled = PdfWrapper(stream).fill({last: other}).read()
    assert_image_button(refilled, blank_stream, last, other, area)
    assert find_widget(refilled, last)["/A"]["/Next"]["/T"] == targets[last]
    for name in kept:
        assert_image_button(refilled, blank_stream, name, image, area)
    assert_page_ownership(refilled)


def test_ppf_2376_radio_groups_keep_checkbox_parameters():
    # creating radio groups, including in a creation that fails, adds no
    # parameters to the ones checkboxes use, and radio groups map shape once
    checkbox_params = list(CheckBoxWidget.USER_PARAMS)
    radio_params = list(RadioWidget.USER_PARAMS)
    form = PdfWrapper(BlankPage())
    for i in range(3):
        form.bulk_create_fields(
            [Fields.RadioGroup(f"radio_{i}", 1, [100, 150], [100 + 50 * i] * 2)]
        )
    with pytest.raises(InvalidInputError):
        form.bulk_create_fields(
            [
                Fields.RadioGroup("radio_3", 1, [100, 150], [300, 300]),
                Fields.TextField("text", 1, 100, 400, font="Missing"),
            ]
        )

    assert checkbox_params == CheckBoxWidget.USER_PARAMS
    assert "shape" not in dict(CheckBoxWidget.USER_PARAMS)
    assert radio_params == RadioWidget.USER_PARAMS
    assert RadioWidget.USER_PARAMS.count(("shape", "shape")) == 1


# the PDF of #2388, which Acrobat saved after signing the field of
# sample_template_with_signature, by its SHA-256, and the SHA-256 fingerprint
# of the self-signed certificate that signed it
PPF_2388_SHA256 = "7792db8abafd410e1f781bb074efdd7f08b13331765e9a1f5bea62fd09096baa"
PPF_2388_SIGNER = "d014a6ef1ef550c99b071cccaa9a4fa0d1f0230a172e4254e7fefad9d5a62a01"
# where its signature's /ByteRange ends, which is the end of the PDF, and how
# many bytes the CMS object at the start of its /Contents string takes
PPF_2388_END = 12562
PPF_2388_CMS_LENGTH = 1355
# where filling the field draws sample_signature.png, 820 x 200 pixels,
# fitted in the 212 x 77 rectangle and centered, from the widget's lower left
# corner
PPF_2388_DRAWN_HEIGHT = 200 * 212 / 820
# a literal string, without parentheses inside, in its appearance's content
PPF_2388_STRING = rb"\((?:\\.|[^\\()])*\)"
PPF_2388_DRAWN_AREA = (0, (77 - PPF_2388_DRAWN_HEIGHT) / 2, 212, PPF_2388_DRAWN_HEIGHT)


def test_ppf_2388_acrobat_signs_field(
    issue_pdf_directory, sample_template_with_signature
):
    # Acrobat kept the field as the page's only annotation and signed the
    # whole PDF, which doesn't ask viewers to draw fields; PyPDFForm reads
    # the field without a value, as in the blank template
    with open(os.path.join(issue_pdf_directory, "PPF-2388.pdf"), "rb") as f:
        reference = f.read()

    assert sha256(reference).hexdigest() == PPF_2388_SHA256
    assert reference.startswith(b"%PDF-1.6")
    assert_signature_widget(reference, sample_template_with_signature, "signature")
    assert_signed_field(reference, "signature", PPF_2388_SIGNER)
    assert_ready_to_sign(reference)
    for stream in (reference, sample_template_with_signature):
        assert PdfWrapper(stream).data == {"signature": None}


def test_ppf_2388_signature_checks_tell_fills_apart(
    issue_pdf_directory, expected_pdfs, sample_template_with_signature, image_samples
):
    # the expected PDF of the signature example, which draws the PNG on the
    # page, passes the drawing check and neither signature check; Acrobat's
    # signature passes both signature checks and not the drawing check, and
    # the blank template passes none of them
    template = sample_template_with_signature
    image = os.path.join(image_samples, "sample_signature.png")
    with open(os.path.join(issue_pdf_directory, "PPF-2388.pdf"), "rb") as f:
        reference = f.read()
    with open(
        os.path.join(
            expected_pdfs, "doc_examples", "lib", "test_fill", "test_fill_sig.pdf"
        ),
        "rb",
    ) as f:
        drawn = f.read()

    assert_drawn_image(drawn, template, "signature", image, PPF_2388_DRAWN_AREA)
    for stream in (reference, template):
        with pytest.raises(AssertionError, match="the template's without signature"):
            assert_drawn_image(
                stream, template, "signature", image, PPF_2388_DRAWN_AREA
            )
    with pytest.raises(AssertionError, match="the fields or annotations changed"):
        assert_signature_widget(drawn, template, "signature")
    with pytest.raises(AssertionError, match="the form has 0 fields named signature"):
        assert_signed_field(drawn, "signature", PPF_2388_SIGNER)
    with pytest.raises(AssertionError, match="^signature has no signature dictionary"):
        assert_signature_widget(template, template, "signature")
    with pytest.raises(AssertionError, match="^signature has no signature dictionary"):
        assert_signed_field(template, "signature", PPF_2388_SIGNER)


@pytest.mark.parametrize(
    ("change", "end", "message"),
    [
        (
            partial(with_changed_byte, index=7, value=b"5"),
            None,
            "doesn't match the covered bytes",
        ),
        (
            partial(with_flipped_contents_byte, index=PPF_2388_CMS_LENGTH - 1),
            None,
            "the signature of signature isn't valid",
        ),
        (
            partial(with_contents_bytes, index=PPF_2388_CMS_LENGTH, value=b"\x01"),
            None,
            "has other bytes than zeros after it",
        ),
        (
            partial(with_contents_bytes, index=2, value=b"\x08\xcc"),
            None,
            "is longer than its /Contents",
        ),
        (
            partial(with_contents_bytes, index=0, value=b"\x31"),
            None,
            "doesn't hold a DER sequence",
        ),
        (
            partial(with_resigned, signer="Jane Roe"),
            None,
            f"is by [0-9a-f]{{64}}, not {PPF_2388_SIGNER}",
        ),
        (
            partial(with_resigned, signer="Jane Roe", byte_range=[0, 3529, 8034, 4528]),
            None,
            "the gap in the signature of signature doesn't follow /Contents",
        ),
        (
            partial(with_resigned, signer="Jane Roe", byte_range=[0, 3528, 8034, 4520]),
            PPF_2388_END - 8,
            f"byte {PPF_2388_END - 8} doesn't end a revision",
        ),
        (
            partial(with_trailing_bytes, data=b"\n"),
            None,
            f"covers {PPF_2388_END} bytes, not {PPF_2388_END + 1}",
        ),
        (with_appended_revision, None, f"covers {PPF_2388_END} bytes, not "),
        (with_rewrite, None, "covers bytes past the end"),
        (
            partial(
                with_field_entry,
                name="signature",
                key="/ByteRange",
                value=pikepdf.Array([0, 3528, 8034, 2000, 10034, 2528]),
                inside=("/V",),
            ),
            None,
            "has 6 /ByteRange numbers",
        ),
        (
            partial(
                with_field_entry,
                name="signature",
                key="/SubFilter",
                value=pikepdf.Name("/ETSI.CAdES.detached"),
                inside=("/V",),
            ),
            None,
            "isn't /adbe.pkcs7.detached",
        ),
    ],
    ids=[
        "covered-byte",
        "damaged-cms",
        "padding",
        "der-length",
        "not-der",
        "wrong-signer",
        "shifted-gap",
        "partial-revision",
        "trailing-bytes",
        "appended-revision",
        "rewrite",
        "two-gaps",
        "subfilter",
    ],
)
def test_ppf_2388_signed_field_check_rejects_edits(
    issue_pdf_directory, change, end, message
):
    # each edit of Acrobat's save breaks something that the signature check
    # requires; the CMS objects by Jane Roe sign the bytes that their
    # /ByteRange covers, so only the signer, the gap or the end is wrong
    with open(os.path.join(issue_pdf_directory, "PPF-2388.pdf"), "rb") as f:
        stream = change(f.read())

    with pytest.raises(AssertionError, match=message):
        assert_signed_field(stream, "signature", PPF_2388_SIGNER, end)


def test_ppf_2388_signed_field_check_allows_other_signers(issue_pdf_directory):
    # a CMS object by another key that signs the same bytes is that key's
    # signature
    with open(os.path.join(issue_pdf_directory, "PPF-2388.pdf"), "rb") as f:
        reference = f.read()

    assert_signed_field(
        with_resigned(reference, "Jane Roe"), "signature", get_fingerprint("Jane Roe")
    )


@pytest.mark.parametrize(
    ("change", "name"),
    [
        (partial(below_unnamed_parent, names=["signature"]), "outer.inner.signature"),
        (partial(with_split_widgets, name="signature", count=1), "signature"),
    ],
    ids=["unnamed-parent", "separate-widget"],
)
def test_ppf_2388_signed_field_check_walks_field_tree(
    issue_pdf_directory, change, name
):
    # the signature field is a kid of "inner", below a field without a name
    # below "outer", or has its widget as a kid without a name; signed again
    # where pikepdf wrote its /Contents string, it is found once by its fully
    # qualified name, through the field without a name, and not again as
    # its widget
    with open(os.path.join(issue_pdf_directory, "PPF-2388.pdf"), "rb") as f:
        stream = with_resigned_around_contents(change(f.read()), "Jane Roe")
    with pikepdf.open(BytesIO(stream)) as pdf:
        (widget,) = pdf.pages[0].Annots
        assert get_full_name(widget) == name

    assert_signed_field(stream, name, get_fingerprint("Jane Roe"))


@pytest.mark.parametrize(
    ("append", "latest"),
    [
        (with_appended_revision, "signature"),
        (
            partial(with_renamed_in_revision, name="signature", new_name="renamed"),
            "renamed",
        ),
    ],
    ids=["title", "rename"],
)
def test_ppf_2388_signed_field_check_reads_signed_revision(
    issue_pdf_directory, append, latest
):
    # with a revision appended, Acrobat's signature still signs its own
    # revision, which names the field "signature" also when the appended
    # revision renames it
    with open(os.path.join(issue_pdf_directory, "PPF-2388.pdf"), "rb") as f:
        stream = append(f.read())

    assert list(PdfWrapper(stream).data) == [latest]
    assert_signed_field(stream, "signature", PPF_2388_SIGNER, PPF_2388_END)
    with pytest.raises(AssertionError, match="^the form has 0 fields named renamed"):
        assert_signed_field(stream, "renamed", PPF_2388_SIGNER, PPF_2388_END)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            partial(
                with_field_entry, name="signature", key="/FT", value=pikepdf.Name.Tx
            ),
            "signature changed /FT",
        ),
        (
            partial(
                with_field_entry,
                name="signature",
                key="/Type",
                value=pikepdf.Name.DocTimeStamp,
                inside=("/V",),
            ),
            "the value of signature isn't /Sig",
        ),
        (
            partial(
                with_field_entry,
                name="signature",
                key="/Rect",
                value=pikepdf.Array([107.5, 688, 319.5, 760]),
            ),
            "signature changed /Rect",
        ),
        (
            partial(
                with_field_entry,
                name="signature",
                key="/MK",
                value=pikepdf.Dictionary(BC=pikepdf.Array([1, 0, 0])),
            ),
            "signature changed /MK",
        ),
        (
            partial(with_field_entry, name="signature", key="/F", value=4),
            "signature has the flags 4, not 132",
        ),
        (
            partial(with_form_entry, key="/SigFlags", value=1),
            "the form's /SigFlags is 1, not 3",
        ),
        (
            partial(with_gray_rollover, name="signature"),
            "signature has a rollover appearance",
        ),
        (
            partial(
                with_appearance_content,
                name="signature",
                old=b"/FRM Do",
                new=b"/FRX Do",
            ),
            r"names resources that it doesn't have: \[b'/FRX'\]",
        ),
        (
            partial(
                with_appearance_content,
                name="signature",
                old=b"/FRM Do",
                new=b"0 0 9 9 re S",
            ),
            "the normal appearance of signature shows no text",
        ),
        (partial(with_page_content, number=1), "page 1 draws something else"),
        (
            partial(with_optional_widget, name="signature", membership=hidden_group),
            "signature is in optional content that is off by default",
        ),
        (
            partial(
                with_optional_appearance_form,
                name="signature",
                names=["/FRM", "/n2"],
                membership=hidden_group,
            ),
            "the normal appearance of signature shows no text",
        ),
        (
            partial(
                with_appearance_form_content,
                name="signature",
                names=["/FRM", "/n2"],
                old=PPF_2388_STRING,
                new=b"()",
            ),
            "the normal appearance of signature shows no text",
        ),
        (
            partial(
                with_appearance_form_content,
                name="signature",
                names=["/FRM", "/n2"],
                old=rb" 0 Tr",
                new=b" 3 Tr",
            ),
            "the normal appearance of signature shows no text",
        ),
        (
            partial(
                with_appearance_form_content,
                name="signature",
                names=["/FRM", "/n2"],
                old=rb"0 g(\s+/T1_0)",
                new=rb"/CS0 cs 0 sc\1",
            ),
            r"names resources that it doesn't have: \[b'/CS0', b'/CS0'\]",
        ),
        (
            partial(
                with_appearance_form_content,
                name="signature",
                names=["/FRM", "/n2"],
                old=rb"/T1_0 1 Tf",
                new=b"/T1_9 1 Tf",
            ),
            r"names resources that it doesn't have: \[b'/T1_9', b'/T1_9'\]",
        ),
    ],
    ids=[
        "field-type",
        "value-type",
        "rect",
        "border",
        "flags",
        "signature-flags",
        "rollover",
        "missing-resource",
        "no-text",
        "page-content",
        "hidden-widget",
        "hidden-text",
        "empty-text",
        "invisible-text",
        "missing-color-space",
        "missing-font",
    ],
)
def test_ppf_2388_signature_widget_check_rejects_edits(
    issue_pdf_directory, sample_template_with_signature, change, message
):
    # each edit of Acrobat's save breaks something that the check of the
    # signed widget requires
    with open(os.path.join(issue_pdf_directory, "PPF-2388.pdf"), "rb") as f:
        stream = change(f.read())

    with pytest.raises(AssertionError, match=message):
        assert_signature_widget(stream, sample_template_with_signature, "signature")


@pytest.mark.parametrize(
    "change",
    [
        partial(
            with_optional_appearance_form,
            name="signature",
            names=["/FRM", "/n2"],
            membership=shown_group,
        ),
        partial(
            with_appearance_form_content,
            name="signature",
            names=["/FRM", "/n2"],
            old=rb"0 g(\s+/T1_0)",
            new=rb"/DeviceGray cs 0 sc\1",
        ),
        partial(
            with_appearance_form_content,
            name="signature",
            names=["/FRM", "/n2"],
            old=PPF_2388_STRING + rb"Tj",
            new=b"()Tj",
        ),
    ],
    ids=["shown-text", "device-gray", "tj-array-only"],
)
def test_ppf_2388_signature_widget_check_allows_equivalent_text(
    issue_pdf_directory, sample_template_with_signature, change
):
    # the Form XObject that shows the text of Acrobat's appearance can be in
    # optional content that is on by default, can set its color in a built-in
    # color space, which needs no resource, and shows text when only the
    # strings of its TJ array have characters
    with open(os.path.join(issue_pdf_directory, "PPF-2388.pdf"), "rb") as f:
        stream = change(f.read())

    assert_signature_widget(stream, sample_template_with_signature, "signature")


def test_ppf_2388_signature_widget_check_reads_each_pdf_by_its_own_objects(
    issue_pdf_directory,
):
    # the template, Acrobat's save without its signature, and the signed
    # widget store an indirect /MK as the same object, but the signed
    # widget's border is red; each PDF's object is compared by its own
    with open(os.path.join(issue_pdf_directory, "PPF-2388.pdf"), "rb") as f:
        reference = f.read()
    template = with_indirect_entry(
        without_field_entry(reference, "signature", "/V"), "signature", "/MK"
    )
    red = with_indirect_entry(
        reference, "signature", "/MK", pikepdf.Dictionary(BC=pikepdf.Array([1, 0, 0]))
    )
    numbers = []
    for stream in (template, red):
        with pikepdf.open(BytesIO(stream)) as pdf:
            numbers.append(get_field(pdf, "signature").MK.objgen)

    assert numbers[0] == numbers[1]
    assert_signature_widget(
        with_indirect_entry(reference, "signature", "/MK"), template, "signature"
    )
    with pytest.raises(AssertionError, match="^signature changed /MK"):
        assert_signature_widget(red, template, "signature")


@pytest.mark.parametrize(
    ("template", "data", "name"),
    [
        ("sample_template.pdf", {"test": "hello"}, "test"),
        (
            os.path.join("dropdown", "sample_template_with_dropdown.pdf"),
            {"dropdown_1": 0},
            "dropdown_1",
        ),
    ],
    ids=["text", "dropdown"],
)
def test_ppf_2388_signing_after_fill_needs_generated_appearances(
    pdf_samples, template, data, name
):
    # with a signature field added, the template can be signed, since its
    # empty fields need no appearance; filling a text field, or selecting a
    # dropdown's first option, which isn't empty, removes the field's
    # appearance, so the fill can't be signed, also after reopening it,
    # until it is reopened with generated appearance streams
    prepared = (
        PdfWrapper(os.path.join(pdf_samples, template))
        .bulk_create_fields(
            [Fields.SignatureField("sign", 1, 300, 30, width=200, height=50)]
        )
        .read()
    )
    filled = PdfWrapper(prepared).fill(data).read()

    assert_ready_to_sign(prepared)
    for stream in (filled, PdfWrapper(filled).read()):
        with pytest.raises(
            AssertionError, match=f"^{name} on page 1 has a value but no normal"
        ):
            assert_ready_to_sign(stream)
    assert_ready_to_sign(PdfWrapper(filled, generate_appearance_streams=True).read())


def test_ppf_2388_signing_needs_generated_appearances_for_viewer_drawn_form(
    issue_pdf_directory,
):
    # PPF-1162.pdf asks viewers to draw its fields; with a signature field
    # added, it can be signed only with generated appearance streams, which
    # remove /NeedAppearances
    path = os.path.join(issue_pdf_directory, "PPF-1162.pdf")
    field = Fields.SignatureField("sign", 1, 300, 30, width=200, height=50)

    with pytest.raises(AssertionError, match="^the form sets /NeedAppearances"):
        assert_ready_to_sign(PdfWrapper(path).bulk_create_fields([field]).read())
    assert_ready_to_sign(
        PdfWrapper(path, generate_appearance_streams=True)
        .bulk_create_fields([field])
        .read()
    )


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            partial(with_form_entry, key="/NeedAppearances", value=True),
            "^the form sets /NeedAppearances",
        ),
        (
            partial(with_value_above, names=["test"], above="hello"),
            "^outer.test on page 1 has a value but no normal appearance",
        ),
        (
            partial(
                with_field_entry,
                name="test",
                key="/V",
                value=pikepdf.String(b"\xfe\xff\x00h"),
            ),
            "^test on page 1 has a value but no normal appearance",
        ),
    ],
    ids=["need-appearances", "inherited-value", "utf-16-value"],
)
def test_ppf_2388_signing_check_rejects_form_and_values(
    template_stream, change, message
):
    # /NeedAppearances true stops signing, and so does a value without an
    # appearance that a field inherits or that is UTF-16BE text
    with pytest.raises(AssertionError, match=message):
        assert_ready_to_sign(change(template_stream))


@pytest.mark.parametrize(
    "change",
    [
        partial(with_form_entry, key="/NeedAppearances", value=False),
        partial(with_field_entry, name="test", key="/V", value=""),
        partial(
            with_field_entry, name="test", key="/V", value=pikepdf.String(b"\xfe\xff")
        ),
    ],
    ids=["need-appearances-false", "empty-value", "empty-utf-16-value"],
)
def test_ppf_2388_signing_check_allows_empty_values(template_stream, change):
    # only /NeedAppearances true asks viewers to draw the fields, and a text
    # field without an appearance can have an empty value, also as UTF-16BE
    # text with only its byte order mark
    assert_ready_to_sign(change(template_stream))


def test_ppf_2388_signing_check_follows_selected_state(template_stream):
    # a value's appearance can be the state of /N that /AS selects, which must
    # exist
    stream = with_appearance_states(template_stream, "test", b"BT ET", "hello")

    assert_ready_to_sign(stream)
    with pytest.raises(AssertionError, match="^test on page 1 has a value but no"):
        assert_ready_to_sign(
            with_field_entry(stream, "test", "/AS", pikepdf.Name("/Missing"))
        )


# when #2390's tests sign, and how /M and the appearance write it
PPF_2390_WHEN = datetime(2026, 12, 28, 14, 5, 9, tzinfo=timezone(timedelta(hours=-6)))
PPF_2390_SHOWN = [
    "Digitally signed by Jane Roe",
    "Date: 2026-12-28 14:05:09 -06:00",
]
# the entries of Acrobat's signature dictionary that only Acrobat writes:
# its build and a description of the appearance for assistive technology
PPF_2390_ACROBAT_ONLY = {"/Prop_Build", "/Prop_AccName"}


def _ppf_2390_sign(stream, key="signature"):
    # signs the field with Jane Roe's digital ID at PPF_2390_WHEN
    digital_id = DigitalSignature(make_digital_id(*make_signer("Jane Roe")))
    return sign_field(stream, key, digital_id, when=PPF_2390_WHEN)


def _ppf_2390_describe(stream):
    # what Acrobat's save and PyPDFForm's signature should share: the
    # header, the form's signature flags, the widget's flags, rectangle and
    # appearances, the size of its normal appearance, and the format of the
    # signature dictionary
    with pikepdf.Pdf.open(BytesIO(stream)) as pdf:
        (widget,) = pdf.pages[0].Annots
        value = widget.V
        return {
            "header": stream[:8],
            "/SigFlags": int(pdf.Root.AcroForm.SigFlags),
            "/F": int(widget.F),
            "/Rect": [float(each) for each in widget.Rect],
            "/AP": sorted(widget.AP.keys()),
            "/BBox": [float(each) for each in widget.AP.N.BBox],
            "/V": sorted(set(value.keys()) - PPF_2390_ACROBAT_ONLY),
            "indirect": widget.V.is_indirect,
            "format": (value.Type, value.Filter, value.SubFilter),
        }


def test_ppf_2390_signs_field_as_acrobat_does(
    issue_pdf_directory, sample_template_with_signature
):
    # signing the blank template's field gives what Acrobat's save of it
    # has, in the terms of #2388's checks and the entries both write; the
    # appearance shows the signer and the time, and the field reads without
    # a value, as in both
    template = sample_template_with_signature
    with open(os.path.join(issue_pdf_directory, "PPF-2388.pdf"), "rb") as f:
        reference = f.read()
    signed = _ppf_2390_sign(template)

    assert_signature_widget(signed, template, "signature")
    assert_signed_field(signed, "signature", get_fingerprint("Jane Roe"))
    assert_ready_to_sign(signed)
    assert _ppf_2390_describe(signed) == _ppf_2390_describe(reference)
    assert [
        operands[-1]
        for operator, operands in get_appearance_operations(signed, "signature")
        if operator in ("Tj", "'")
    ] == PPF_2390_SHOWN
    assert PdfWrapper(signed).data == {"signature": None}


def test_ppf_2390_rejects_acrobat_signature(issue_pdf_directory):
    # Acrobat's save already has a signature, which signing again would break
    with open(os.path.join(issue_pdf_directory, "PPF-2388.pdf"), "rb") as f:
        reference = f.read()

    with pytest.raises(InvalidOperationError) as error:
        _ppf_2390_sign(reference)

    assert str(error.value) == (
        "Cannot sign signature field 'signature': "
        "field 'signature' already has a signature."
    )


def test_ppf_2390_signs_filled_form(template_stream):
    # a form filled with generated appearances, with a signature field
    # added, is ready to sign and keeps its values when signed
    data = {"test": "hello", "check": True}
    prepared = (
        PdfWrapper(template_stream, generate_appearance_streams=True)
        .fill(data)
        .bulk_create_fields(
            [Fields.SignatureField("sign", 1, 300, 30, width=200, height=50)]
        )
        .read()
    )
    signed = _ppf_2390_sign(prepared, "sign")

    assert_ready_to_sign(prepared)
    assert_signature_widget(signed, prepared, "sign")
    assert_signed_field(signed, "sign", get_fingerprint("Jane Roe"))
    values = PdfWrapper(signed).data
    assert {key: values[key] for key in data} == data
    assert values["sign"] is None


# why #2404's widgets can't be signed
PPF_2404_NO_ZOOM = (
    "its widget has the NoZoom flag, so the signature text may be clipped at "
    "other zoom levels."
)
PPF_2404_NO_ROTATE = (
    "its widget has the NoRotate flag, so the signature text may be clipped "
    "when the page or view is rotated."
)


@pytest.mark.parametrize(
    ("crop", "rect", "flags", "reason"),
    [
        # the page shows only the bottom 12 points of the widget, 107.5 688
        # 319.5 765; zoomed in, a viewer that honors NoZoom draws the
        # appearance smaller, from the widget's top left corner, which the
        # page doesn't show
        ([0, 0, 595, 700], None, 4 | 8, PPF_2404_NO_ZOOM),
        # the page shows 95 of the widget's 200 points across; zoomed out, a
        # viewer that honors NoZoom draws the appearance larger, past the
        # page's right edge
        (None, [500, 700, 700, 750], 4 | 8, PPF_2404_NO_ZOOM),
        # a viewer that honors NoRotate when its view is turned keeps the
        # widget upright, though the page isn't
        (None, None, 4 | 16, PPF_2404_NO_ROTATE),
    ],
    ids=["no_zoom_cropped", "no_zoom_near_edge", "no_rotate"],
)
def test_ppf_2404_rejects_widget_drawn_by_view(
    sample_template_with_signature, crop, rect, flags, reason
):
    # where a viewer that honors NoZoom or NoRotate draws the widget depends
    # on how the page is viewed, so no one part of it is sure to show the
    # signature's text
    def change(pdf):
        if crop is not None:
            pdf.pages[0].obj.CropBox = pikepdf.Array(crop)
        widget = get_field(pdf, "signature")
        if rect is not None:
            widget.Rect = pikepdf.Array(rect)
        widget.F = flags

    template = edit_pdf(sample_template_with_signature, change)

    with pytest.raises(UnsupportedFeatureError) as error:
        _ppf_2390_sign(template)

    assert str(error.value) == f"Cannot sign signature field 'signature': {reason}"


# the values of the fields of sample_template_filled other than "test"
PPF_2398_OTHERS = {
    "check": "/Yes",
    "check_2": "/Yes",
    "check_3": "/Yes",
    "test_2": "test2",
    "test_3": "test3",
}


@pytest.mark.parametrize(
    ("change", "name"),
    [
        (partial(below_unnamed_parent, names=["test"]), "outer.inner.test"),
        (
            lambda stream: below_unnamed_parent(
                with_split_widgets(stream, "test", 2), ["test"]
            ),
            "outer.inner.test",
        ),
        (partial(with_unnamed_widget_parent, name="test"), "test"),
        (partial(with_empty_widget_kids, name="test"), "test"),
        (partial(with_nested_unnamed_kids, name="test", depth=3), "test"),
        (partial(with_shared_empty_kids, names=["test", "test_2"]), "test"),
    ],
    ids=[
        "unnamed-parent",
        "split-widgets",
        "unnamed-widget-parent",
        "empty-widget-kids",
        "nested-unnamed-kids",
        "shared-empty-kids",
    ],
)
def test_ppf_2398_catalog_walks_follow_unnamed_fields(
    template_filled_stream, assert_catalog_fields, change, name
):
    # each builder puts fields without a name, or /Kids arrays that list no
    # kid, in the tree of "test"; the catalog checks find "test" once, with its
    # value, by its fully qualified name, which leaves out the fields without
    # a name, and find neither those fields, "outer" nor the widgets as
    # fields; the corpus reader finds the widgets in the catalog
    stream = change(template_filled_stream)
    fields = {**PPF_2398_OTHERS, name: "test"}

    assert describe_catalog(stream)["fields"] == fields
    assert_catalog_fields(stream, list(fields))
    with pikepdf.open(BytesIO(stream)) as pdf:
        assert read_pdf(pdf)["catalog"] == {
            "without_widgets": [],
            "unlisted_widgets": 0,
        }


@pytest.mark.parametrize(
    ("change", "repeated"),
    [
        (
            partial(with_unnamed_kid_cycle, name="test", to_field=False),
            lambda field: field.Kids[1],
        ),
        (
            partial(with_unnamed_kid_cycle, name="test", to_field=True),
            lambda field: field,
        ),
        (partial(with_kids_array_cycle, name="test"), lambda field: field.Kids),
    ],
    ids=["self", "field", "kids-array"],
)
def test_ppf_2398_catalog_walks_stop_at_unnamed_cycle(
    template_filled_stream, assert_catalog_fields, change, repeated
):
    # after the widget of "test", a field without a name has itself or
    # "test" as its only kid, or is a direct kid in the indirect /Kids of
    # "test" and has that array as its /Kids; each catalog check fails when
    # it reaches that object again, and names it, and the corpus reader
    # reads each object once and finds the widget in the catalog
    stream = change(template_filled_stream)
    with pikepdf.open(BytesIO(stream)) as pdf:
        number, generation = repeated(get_field(pdf, "test")).objgen
        assert read_pdf(pdf)["catalog"] == {
            "without_widgets": [],
            "unlisted_widgets": 0,
        }
    message = f"^the field tree reaches {number} {generation} R twice"

    with pytest.raises(AssertionError, match=message):
        describe_catalog(stream)
    with pytest.raises(AssertionError, match=message):
        assert_catalog_fields(stream, [*PPF_2398_OTHERS, "test"])


def test_ppf_2398_full_names_stop_at_parent_cycle(template_filled_stream):
    # "test" is below "inner", below a field without a name, below "outer",
    # and the field without a name is its own parent; describe_catalog fails
    # when the full name of "test" reaches that field again, and names it
    stream = below_unnamed_parent_cycle(template_filled_stream, ["test"])
    with pikepdf.open(BytesIO(stream)) as pdf:
        number, generation = get_field(pdf, "outer").Kids[0].objgen

    with pytest.raises(
        AssertionError, match=f"^the /Parent chain reaches {number} {generation} R"
    ):
        describe_catalog(stream)


@pytest.mark.parametrize("cycle", [False, True], ids=["chain", "cycle"])
def test_ppf_2398_corpus_reader_follows_direct_actions(cycle):
    # a button on page 1 starts a chain of six direct actions, by /Next, of
    # which only the last resets a field on page 2, or a chain of three
    # whose last /Next is an indirect array that holds the last action; the
    # corpus reader reads each action once and finds that page 1 can't be
    # extracted
    stream = build_cross_page_reset_chain(3 if cycle else 6, cycle)
    with pikepdf.open(BytesIO(stream)) as pdf:
        assert read_pdf(pdf)["cross_page_pages"] == [0]


@pytest.mark.parametrize(
    ("change", "name"),
    [
        (partial(below_unnamed_parent, names=["signature"]), "outer.inner.signature"),
        (
            lambda stream: below_unnamed_parent(
                with_split_widgets(stream, "signature", 2), ["signature"]
            ),
            "outer.inner.signature",
        ),
        (partial(with_unnamed_widget_parent, name="signature"), "signature"),
    ],
    ids=["unnamed-parent", "split-widgets", "unnamed-widget-parent"],
)
def test_ppf_2398_signature_widget_check_follows_unnamed_fields(
    issue_pdf_directory, sample_template_with_signature, change, name
):
    # the signature field of Acrobat's save and of the blank template is
    # below "inner", below a field without a name, below "outer", with its
    # widget merged with it or split into two kids without a name, or one of
    # its two widgets is the kid of a field without a name below it; the
    # check of the signed widgets finds the field once by its fully qualified
    # name, and its widgets as widgets, not as fields
    with open(os.path.join(issue_pdf_directory, "PPF-2388.pdf"), "rb") as f:
        stream = change(f.read())

    assert_signature_widget(stream, change(sample_template_with_signature), name)


@pytest.mark.parametrize(
    "options",
    [{}, {"need_appearances": True}, {"generate_appearance_streams": True}],
    ids=["default", "need-appearances", "generate-appearance-streams"],
)
def test_ppf_2391_keeps_acrobat_signature(issue_pdf_directory, tmp_path, options):
    # the example of #2391: reading or writing Acrobat's save rewrote it, with
    # its old /ByteRange, and now gives its bytes, which its signature covers
    with open(os.path.join(issue_pdf_directory, "PPF-2388.pdf"), "rb") as f:
        signed = f.read()
    pdf = PdfWrapper(signed, **options)
    dest = BytesIO()
    path = tmp_path / "output.pdf"

    pdf.write(dest)
    pdf.write(path)

    assert dest.getvalue() == pdf.read() == path.read_bytes() == signed
    assert_signed_field(pdf.read(), "signature", PPF_2388_SIGNER)
    assert PdfWrapper(path).read() == signed


@pytest.mark.parametrize(
    "change",
    [
        lambda pdf, _, __: setattr(pdf.widgets["signature"], "readonly", True),
        lambda pdf, _, __: pdf.pages[0],
        lambda pdf, blank, _: PdfArray([pdf, PdfWrapper(blank)]).merge(),
        lambda pdf, _, image: pdf.fill({"signature": image}),
    ],
    ids=["readonly", "extract", "merge", "fill-image"],
)
def test_ppf_2391_rejects_changes_to_acrobat_signature(
    issue_pdf_directory, sample_template_with_signature, image_samples, change
):
    # what #2388 found to break the signature of Acrobat's save raises before
    # anything changes
    with open(os.path.join(issue_pdf_directory, "PPF-2388.pdf"), "rb") as f:
        signed = f.read()
    pdf = PdfWrapper(signed)
    image = os.path.join(image_samples, "sample_signature.png")

    with pytest.raises(InvalidOperationError) as error:
        change(pdf, sample_template_with_signature, image)

    assert "since the PDF is signed" in str(error.value)
    assert pdf.widgets["signature"].readonly is not True
    assert pdf.data == {"signature": None}
    assert pdf.read() == signed


@pytest.mark.parametrize(
    ("template", "data", "name"),
    [
        ("sample_template.pdf", {"test": "test"}, "test"),
        (
            os.path.join("dropdown", "sample_template_with_dropdown.pdf"),
            {"dropdown_1": 0},
            "dropdown_1",
        ),
    ],
    ids=["text", "dropdown"],
)
def test_ppf_2392_fill_signs_only_with_generated_appearances(
    pdf_samples, template, data, name
):
    # what #2388 predicted: filling a text field or a dropdown and signing in
    # one fill raises by default, naming the field, and signs with generated
    # appearance streams; a PDF filled by default signs once it is reopened
    # with them
    prepared = (
        PdfWrapper(os.path.join(pdf_samples, template))
        .bulk_create_fields(
            [Fields.SignatureField("sign", 1, 300, 30, width=200, height=50)]
        )
        .read()
    )
    identity = make_digital_id(*make_signer("Jane Roe"))

    with pytest.raises(InvalidOperationError) as error:
        PdfWrapper(prepared).fill({**data, "sign": DigitalSignature(identity)})
    assert f"field '{name}' on page 1 has a value" in str(error.value)
    assert str(error.value).endswith("generate_appearance_streams=True.")

    signed = (
        PdfWrapper(prepared, generate_appearance_streams=True)
        .fill({**data, "sign": DigitalSignature(identity)})
        .read()
    )
    assert_signed_field(signed, "sign", get_fingerprint("Jane Roe"))
    assert_ready_to_sign(signed)
    assert PdfWrapper(signed).data[name] == next(iter(data.values()))

    filled = PdfWrapper(prepared).fill(data).read()
    with pytest.raises(InvalidOperationError):
        PdfWrapper(filled).fill({"sign": DigitalSignature(identity)})
    reopened = PdfWrapper(filled, generate_appearance_streams=True)
    reopened.fill({"sign": DigitalSignature(identity)})
    assert_signed_field(reopened.read(), "sign", get_fingerprint("Jane Roe"))


def test_ppf_2392_signs_viewer_drawn_form_with_generated_appearances(
    issue_pdf_directory, tmp_path
):
    # PPF-1162.pdf asks viewers to draw its fields, so signing it alone
    # raises by default and with need_appearances, in Python and the CLI, and
    # signs with generated appearance streams, which remove /NeedAppearances
    field = Fields.SignatureField("sign", 1, 300, 30, width=200, height=50)
    prepared = (
        PdfWrapper(os.path.join(issue_pdf_directory, "PPF-1162.pdf"))
        .bulk_create_fields([field])
        .read()
    )
    identity = make_digital_id(*make_signer("Jane Roe"))
    asks = "the form asks PDF viewers to draw its fields (/NeedAppearances)"

    for options in ({}, {"need_appearances": True}):
        with pytest.raises(InvalidOperationError, match=re.escape(asks)):
            PdfWrapper(prepared, **options).fill({"sign": DigitalSignature(identity)})
    signed = (
        PdfWrapper(prepared, generate_appearance_streams=True)
        .fill({"sign": DigitalSignature(identity)})
        .read()
    )
    assert_signed_field(signed, "sign", get_fingerprint("Jane Roe"))
    assert_ready_to_sign(signed)

    pdf, data = tmp_path / "PPF-1162.pdf", tmp_path / "data.yaml"
    pdf.write_bytes(prepared)
    (tmp_path / "signer.p12").write_bytes(identity)
    data.write_text(f"sign: {tmp_path / 'signer.p12'}\n")
    for options, exit_code in (([], 2), (["--generate-appearance-streams"], 0)):
        output = tmp_path / f"output-{exit_code}.pdf"
        result = CliRunner().invoke(
            cli_app,
            [
                *options,
                "fill",
                str(pdf),
                "-f",
                str(data),
                "-o",
                str(output),
                "--signature-passwords-from-stdin",
            ],
            input='{"sign": null}',
            env={"COLUMNS": "250"},
        )
        if exit_code:
            # without ANSI escapes, which Typer adds to option names in CI
            assert_cli_error(
                result,
                asks,
                "--generate-appearance-streams.",
                output_path=str(output),
                exit_code=exit_code,
            )
        else:
            assert result.exit_code == 0, result.output
            assert_signed_field(
                output.read_bytes(), "sign", get_fingerprint("Jane Roe")
            )


# paths that open() raises an error of this class for, and the words of its
# message on every platform; Windows can name a file with an unpaired surrogate
UNUSABLE_PATHS = [
    pytest.param("a\0.png", ValueError, "embedded null", id="null"),
    pytest.param(
        "\ud800.png",
        UnicodeEncodeError,
        "surrogates not allowed",
        id="unencodable",
        marks=pytest.mark.skipif(
            sys.platform == "win32", reason="Windows can name such a file"
        ),
    ),
]

# each way to give PyPDFForm a path that it reads, and how its errors name it
PATH_READS = [
    pytest.param(
        lambda samples, path: PdfWrapper(
            os.path.join(samples, "sample_template_with_image_field.pdf")
        ).fill({"image_1": path}),
        "Image field 'image_1'",
        id="image",
    ),
    pytest.param(
        lambda samples, path: drawing_signatures(
            PdfWrapper(
                os.path.join(samples, "signature", "sample_template_with_signature.pdf")
            )
        ).fill({"signature": path}),
        "Signature field 'signature'",
        id="drawn-signature",
    ),
    pytest.param(
        lambda samples, path: PdfWrapper(
            os.path.join(samples, "signature", "sample_template_with_signature.pdf")
        ).fill({"signature": DigitalSignature(path)}),
        "Signature field 'signature'",
        id="digital-id",
    ),
    pytest.param(
        lambda _samples, path: PdfWrapper(path),
        "PdfWrapper argument 'template'",
        id="template",
    ),
    pytest.param(
        lambda samples, path: PdfWrapper(
            os.path.join(samples, "sample_template.pdf")
        ).register_font("font", path),
        "register_font argument 'ttf_file'",
        id="font",
    ),
    pytest.param(
        lambda samples, path: PdfWrapper(
            os.path.join(samples, "sample_template.pdf")
        ).draw([RawElements.RawImage(path, 1, 100, 100, 50, 50)]),
        "RawImage at index 0 argument 'image'",
        id="raw-image",
    ),
]


@pytest.mark.parametrize(("path", "original", "words"), UNUSABLE_PATHS)
@pytest.mark.parametrize(("read", "subject"), PATH_READS)
def test_ppf_2414_unusable_path_is_invalid_input(
    pdf_samples, read, subject, path, original, words
):
    # a path that can't name a file raises an InvalidInputError that names
    # the field or argument, as a path that doesn't exist does, and is also
    # of the class of the error open() raised, which is its cause, so an
    # except clause for either catches it
    with pytest.raises(InvalidInputError) as error:
        read(pdf_samples, path)

    assert_error_category(error.value, InvalidInputError, ValueError)
    assert isinstance(error.value, original)
    assert type(error.value.__cause__) is original
    assert str(error.value) == f"{subject}: {error.value.__cause__}"
    assert words in str(error.value)


@pytest.mark.parametrize(("read", "subject"), PATH_READS)
def test_ppf_2414_keeps_errors_from_fspath(pdf_samples, read, subject):
    # a path-like object gives its path before anything is opened, so an
    # error of its own, even a ValueError, reaches the caller as it is
    failure = type("PathFailure", (ValueError,), {})
    error = failure("from __fspath__")

    def fail(_self):
        raise error

    with pytest.raises(failure) as raised:
        read(pdf_samples, type("FailingPath", (), {"__fspath__": fail})())

    assert raised.value is error
    assert subject not in str(raised.value)


@pytest.mark.parametrize(("path", "original", "words"), UNUSABLE_PATHS)
@pytest.mark.parametrize(
    ("command", "template", "data", "subject"),
    [
        (
            ["fill"],
            "sample_template_with_image_field.pdf",
            lambda path: {"image_1": path},
            "Image field 'image_1'",
        ),
        (
            ["fill"],
            os.path.join("signature", "sample_template_with_signature.pdf"),
            lambda path: {"signature": {"path": path, "draw_on_page": True}},
            "Signature field 'signature'",
        ),
        (
            ["create", "raw"],
            "sample_template.pdf",
            lambda path: {
                "image": [
                    {
                        "image": path,
                        "page_number": 1,
                        "x": 100,
                        "y": 100,
                        "width": 50,
                        "height": 50,
                    }
                ]
            },
            "RawImage at index 0 argument 'image'",
        ),
        (
            ["create", "raw"],
            "sample_template.pdf",
            lambda path: {
                "text": [
                    {"text": "new", "page_number": 1, "x": 100, "y": 100, "font": path}
                ]
            },
            "register_font argument 'ttf_file'",
        ),
        (
            ["create", "field"],
            "sample_template.pdf",
            lambda path: {
                "text": [
                    {"name": "new", "page_number": 1, "x": 100, "y": 100, "font": path}
                ]
            },
            "register_font argument 'ttf_file'",
        ),
        (
            ["update", "field"],
            "sample_template.pdf",
            lambda path: {"test": {"font": path}},
            "register_font argument 'ttf_file'",
        ),
    ],
    ids=[
        "fill-image",
        "fill-drawn-signature",
        "draw-image",
        "draw-text-font",
        "create-field-font",
        "update-field-font",
    ],
)
def test_ppf_2414_cli_reports_unusable_path(
    pdf_samples, tmp_path, command, template, data, subject, path, original, words
):
    # such a path in a data file is an input error, with exit status 2, as a
    # path that doesn't exist is, and nothing is written; JSON writes the
    # characters as escapes, and the message doesn't depend on the original
    # error's class
    data_path, output = tmp_path / "data.json", tmp_path / "output.pdf"
    data_path.write_text(json.dumps(data(path)))

    result = CliRunner().invoke(
        cli_app,
        [
            *command,
            os.path.join(pdf_samples, template),
            "-f",
            str(data_path),
            "-o",
            str(output),
        ],
        env={"COLUMNS": "250"},
    )

    assert_cli_error(
        result,
        f"Invalid value for --file: {subject}: ",
        words,
        output_path=str(output),
    )


# each way to give write a path that can't name a file, the class of the error
# Python raises for it, and the words of its message on every platform; only
# Windows decodes a bytes path, and it can name a file with an unpaired surrogate
UNUSABLE_DESTINATIONS = [
    pytest.param("a\0.pdf", ValueError, "embedded null", id="null"),
    pytest.param(b"a\0.pdf", ValueError, "embedded null", id="null-bytes"),
    pytest.param(Path("a\0.pdf"), ValueError, "embedded null", id="null-path-like"),
    pytest.param(
        "\ud800.pdf",
        UnicodeEncodeError,
        "surrogates not allowed",
        id="unencodable",
        marks=pytest.mark.skipif(
            sys.platform == "win32", reason="Windows can name such a file"
        ),
    ),
    pytest.param(
        Path("\ud800.pdf"),
        UnicodeEncodeError,
        "surrogates not allowed",
        id="unencodable-path-like",
        marks=pytest.mark.skipif(
            sys.platform == "win32", reason="Windows can name such a file"
        ),
    ),
    pytest.param(
        b"\xff.pdf",
        UnicodeDecodeError,
        "invalid start byte",
        id="undecodable-bytes",
        marks=pytest.mark.skipif(
            sys.platform != "win32", reason="POSIX doesn't decode a bytes path"
        ),
    ),
]


@pytest.mark.parametrize(("dest", "original", "words"), UNUSABLE_DESTINATIONS)
def test_ppf_2416_unusable_path_is_output_error(
    template_stream, tmp_path, monkeypatch, dest, original, words
):
    # a path that can't name a file raises an OutputError, as a directory
    # that doesn't exist does, that is also of the class of the error Python
    # raised for it, which is its cause; nothing is written, and the queued
    # change stays queued for a retry
    monkeypatch.chdir(tmp_path)
    obj = PdfWrapper(template_stream)
    obj.widgets["test"].font_size = 14

    with pytest.raises(OutputError) as error:
        obj.write(dest)

    assert_error_category(error.value, OutputError, ValueError)
    assert isinstance(error.value, original)
    assert type(error.value.__cause__) is original
    assert str(error.value) == f"Cannot write the PDF: {error.value.__cause__}"
    assert words in str(error.value)
    assert not list(tmp_path.iterdir())

    obj.write("output.pdf")
    assert PdfWrapper("output.pdf").widgets["test"].font_size == 14


def test_ppf_2416_keeps_errors_from_fspath(template_stream):
    # a path-like object gives its path before the handler, so an error of
    # its own, even a ValueError, reaches the caller as it is
    failure = type("PathFailure", (ValueError,), {})
    error = failure("from __fspath__")

    def fail(_self):
        raise error

    with pytest.raises(failure) as raised:
        PdfWrapper(template_stream).write(
            type("FailingPath", (), {"__fspath__": fail})()
        )

    assert raised.value is error
    assert "Cannot write the PDF" not in str(raised.value)


def test_ppf_2415_signed_fields_have_no_sample(
    issue_pdf_directory, sample_template_with_signature
):
    # the example of #2415: the signed field's sample was the path to a
    # digital ID, in a PDF that fill() signed and in Acrobat's save, though a
    # signed PDF can't be filled; the CLI prints the same sample
    identity = DigitalSignature(make_digital_id(*make_signer("Jane Roe")))
    signed = (
        PdfWrapper(sample_template_with_signature).fill({"signature": identity}).read()
    )
    acrobat = os.path.join(issue_pdf_directory, "PPF-2388.pdf")

    assert PdfWrapper(signed).sample_data == {}
    assert PdfWrapper(acrobat).sample_data == {}
    result = CliRunner().invoke(cli_app, ["inspect", "sample", acrobat])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {}


def test_ppf_2423_flags_reach_field_of_flagged_widget(template_stream):
    # the example of #2423: "test" is a field that is Required (/Ff 2), with
    # a kid widget that has field flags of its own (/Ff 0), which qpdf and
    # MuPDF read first; PyPDFForm and pypdf read the field's, as #2425 fixed
    stream = with_flagged_kid_widget(template_stream, "test", 0, field_flags=2)

    filled = PdfWrapper(stream).fill({"test": "x"}, readonly=True).read()
    assert PdfWrapper(filled).widgets["test"].readonly is True
    assert (PdfReader(BytesIO(filled)).get_fields() or {})["test"]["/Ff"] == 3
    assert get_kid_flags(filled, "test") == (3, 1)

    styled = PdfWrapper(stream)
    styled.widgets["test"].multiline = True
    assert get_kid_flags(styled.read(), "test") == (4098, 4096)

    # clearing a flag reaches the field too, even when only the field has it
    cleared = PdfWrapper(stream)
    cleared.widgets["test"].required = False
    assert get_kid_flags(cleared.read(), "test") == (0, 0)
    multiline = with_flagged_kid_widget(template_stream, "test", 0, field_flags=4096)
    cleared = PdfWrapper(multiline)
    cleared.widgets["test"].multiline = False
    assert get_kid_flags(cleared.read(), "test") == (0, 0)


def test_ppf_2425_field_flags_of_flagged_widget_are_read(template_stream):
    # the example of #2425: "test" is a field with a kid widget that has
    # field flags of its own (/Ff 0), which qpdf and MuPDF read first;
    # PyPDFForm reads the field's, as pypdf, Poppler and PDFium do
    required = with_flagged_kid_widget(template_stream, "test", 0, field_flags=2)
    assert (PdfReader(BytesIO(required)).get_fields() or {})["test"]["/Ff"] == 2
    assert PdfWrapper(required).widgets["test"].required is True

    # a Multiline field is drawn on two lines
    multiline = with_flagged_kid_widget(template_stream, "test", 0, field_flags=4096)
    assert PdfWrapper(multiline).widgets["test"].multiline is True
    filled = PdfWrapper(multiline, generate_appearance_streams=True).fill(
        {"test": "first\nsecond"}
    )
    with pikepdf.open(BytesIO(filled.read())) as pdf:
        (widget,) = get_field(pdf, "test").Kids
        assert [
            bytes(args[0])
            for args, _ in pikepdf.parse_content_stream(widget.AP.N, "Tj")
        ] == [b"first", b"second"]

    # a Password field has no appearance, so the viewer draws the mask
    password = with_flagged_kid_widget(template_stream, "test", 0, field_flags=8192)
    filled = PdfWrapper(password, generate_appearance_streams=True).fill(
        {"test": "secret"}
    )
    assert "/AP" not in find_widget(filled.read(), "test")


@pytest.mark.parametrize("draw_on_page", [False, True], ids=["button", "page"])
@pytest.mark.parametrize("alpha", [bytes([0, 128]), None], ids=["partial", "opaque"])
def test_ppf_2444_fill_palette_png(
    sample_template_with_image_field, draw_on_page, alpha
):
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
        assert_image_button(
            stream, template, "image_1", image, PPF_2345_ICON_AREA, alpha=alpha
        )


@pytest.mark.parametrize("alpha", [128, 0], ids=["partial", "transparent"])
def test_ppf_2444_draw_rotated_palette_png(template_stream, alpha):
    # The first palette entry is opaque red. A 45-degree turn expands the
    # two pixels to a 4 x 3 canvas with transparent space around them.
    image = palette_key_png(bytes([255, alpha]))
    raw = RawElements.RawImage(image, 1, 100, 100, 200, 100, rotation=45)
    stream = PdfWrapper(template_stream).draw([raw]).read()

    clear = (0, 0, 0, 0)
    expected = pixels_png(
        [
            [clear] * 4,
            [clear, (255, 0, 0, 255), (0, 0, 0, alpha), clear],
            [clear] * 4,
        ]
    )
    assert_drawn_raw_images(
        stream, template_stream, 1, [((100, 100, 200, 100), expected, None)]
    )
