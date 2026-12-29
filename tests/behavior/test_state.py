import os
from io import BytesIO, StringIO
from unittest.mock import patch

import pytest
from pikepdf import Pdf, String

from PyPDFForm import (
    Annotations,
    BlankPage,
    Fields,
    InvalidInputError,
    OutputError,
    PdfArray,
    PdfWrapper,
    RawElements,
)
from tests.support.builders import save, without_default_appearance
from tests.support.checks import field_graph


@pytest.mark.parametrize(
    "template",
    [
        "sample_template.pdf",
        "sample_template_sejda.pdf",
        "sample_template_with_radio_button.pdf",
        os.path.join("dropdown", "sample_template_with_dropdown.pdf"),
    ],
)
def test_fill_readonly_updates_widgets(
    pdf_samples, template, assert_widgets_match_output
):
    obj = PdfWrapper(os.path.join(pdf_samples, template))
    obj.fill(obj.sample_data, readonly=True)

    assert all(widget.readonly is True for widget in obj.widgets.values())
    assert not any(widget.hooks_to_trigger for widget in obj.widgets.values())
    assert_widgets_match_output(obj)


def test_operations_keep_widgets_matching_output(
    template_stream, data_dict, assert_widgets_match_output
):
    obj = PdfWrapper(template_stream)
    obj.widgets["test"].x = 200
    obj.widgets["check"].readonly = True
    assert_widgets_match_output(obj)

    obj.fill(data_dict)
    assert_widgets_match_output(obj)

    obj.remove_fields(["test_2", "check_2"])
    assert_widgets_match_output(obj)

    other = PdfWrapper(template_stream).fill(data_dict, readonly=True)
    merged, _ = PdfArray([obj, other]).merge()
    for each in (merged, obj, other):
        assert_widgets_match_output(each)


def test_commit_widget_key_updates_does_not_replay_hooks(
    template_stream, assert_widgets_match_output
):
    obj = PdfWrapper(template_stream)
    obj.widgets["test"].tooltip = "tooltip"
    obj.widgets["test"].font_size = 20
    obj.read()
    obj.widgets["test"].readonly = False
    obj.fill({"test": "test"}, readonly=True)

    obj.update_widget_key("test", "renamed")
    obj.commit_widget_key_updates()
    stream = obj.read()

    renamed = obj.widgets["renamed"]
    # the earlier readonly=False is not applied again over the fill
    assert renamed.readonly is True
    assert not renamed.hooks_to_trigger
    # properties the PDF doesn't store are kept from the old widget
    assert renamed.font_size == 20
    assert obj.read() == stream
    assert_widgets_match_output(obj)


def test_commit_widget_key_updates_keeps_pending_value(
    template_stream, assert_round_trip
):
    obj = PdfWrapper(template_stream)
    obj.widgets["test"].tooltip = "tooltip"
    obj.read()
    # assigned without filling, so only the wrapper has it
    obj.widgets["test"].value = "pending text"

    obj.update_widget_key("test", "renamed").commit_widget_key_updates()
    assert not obj.widgets["renamed"].hooks_to_trigger

    obj.fill({})
    assert_round_trip(obj, {"renamed": "pending text"})


def test_failed_hook_reverts_queued_updates(
    template_stream, assert_widgets_match_output
):
    obj = PdfWrapper(without_default_appearance(template_stream, "test"))
    original = obj.read()
    x = obj.widgets["test_2"].x
    obj.widgets["test_2"].x = 300
    obj.widgets["test"].font_size = 20

    # the font size can't be set without a default appearance
    with pytest.raises(ValueError, match="Cannot change /DA"):
        obj.read()

    assert obj.widgets["test_2"].x == x
    assert obj.widgets["test"].font_size is None
    assert not any(widget.hooks_to_trigger for widget in obj.widgets.values())
    # later reads don't retry the failed updates
    assert obj.read() == original
    assert obj.read() == original
    assert_widgets_match_output(obj)

    obj.widgets["test_2"].x = 300
    assert PdfWrapper(obj.read()).widgets["test_2"].x == 300


@pytest.mark.parametrize(
    ("call", "step", "key"),
    [
        ("fill", "apply_widget_hooks", "name"),
        ("fill", "trigger_widget_hooks", "city"),
        ("read", "trigger_widget_hooks", "name"),
    ],
    ids=["fill-appearance", "fill-choices", "read"],
)
def test_interrupted_hook_keeps_queued_updates(call, step, key):
    # the hooks are applied to copies, so a caller that handles an
    # interruption, such as Ctrl+C, keeps the queued updates and the PDF as
    # they were, and a retry applies them; a hook that fails discards them
    # instead, since they would fail again
    form = PdfWrapper(BlankPage()).bulk_create_fields(
        [
            Fields.TextField("name", 1, 100, 600),
            Fields.DropdownField("city", 1, 100, 400, options=["Paris", "Rome"]),
        ]
    )
    widget = form.widgets[key]
    if key == "name":
        widget.font_size = 20
    else:
        widget.choices = ["Paris", "Rome", "Oslo"]
    queued = list(widget.hooks_to_trigger)
    before = (vars(form)["_stream"], form.data)
    run = form.read if call == "read" else lambda: form.fill({"name": "Jane Roe"})

    with (
        patch(f"PyPDFForm._lib.wrapper.staging.{step}", side_effect=KeyboardInterrupt),
        pytest.raises(KeyboardInterrupt),
    ):
        run()

    assert (vars(form)["_stream"], form.data) == before
    assert form.widgets[key] is widget
    assert widget.hooks_to_trigger == queued
    stored = PdfWrapper(form.fill({"name": "Jane Roe"}).read()).widgets
    assert stored["name"].value == "Jane Roe"
    if key == "name":
        assert stored["name"].font_size == 20
    else:
        assert stored["city"].choices == ("Paris", "Rome", "Oslo")


@pytest.mark.parametrize(
    ("choices", "index"), [(["bar"], 0), (["x", "y"], None)], ids=["moved", "cleared"]
)
def test_failed_hook_reverts_dropdown_selection(
    sample_template_with_dropdown, choices, index, assert_widgets_match_output
):
    obj = PdfWrapper(sample_template_with_dropdown).fill({"dropdown_1": 1})
    original = obj.read()
    widget = obj.widgets["dropdown_1"]
    widget.choices = choices
    assert widget.value == index

    with (
        patch(
            "PyPDFForm._lib.wrapper.staging.trigger_widget_hooks",
            side_effect=RuntimeError,
        ),
        pytest.raises(RuntimeError),
    ):
        obj.read()

    # the selection is restored with the choices
    assert widget.choices == ("foo", "bar", "foobar", " ")
    assert widget.value == 1
    assert obj.read() == original
    assert_widgets_match_output(obj)


def test_new_choices_follow_assigned_none(sample_template_with_dropdown):
    obj = PdfWrapper(sample_template_with_dropdown).fill({"dropdown_1": 1})
    obj.widgets["dropdown_1"].value = 3
    obj.widgets["dropdown_1"].value = None
    obj.widgets["dropdown_1"].choices = ["bar", "foo"]
    output = obj.read()

    # None puts back the PDF's selection, "bar", which the new choices move,
    # in the wrapper as in the PDF, where the wrapper read None
    assert obj.data["dropdown_1"] == PdfWrapper(output).data["dropdown_1"] == 0


def test_assigned_choices_are_a_snapshot(
    sample_template_with_dropdown, assert_widgets_match_output
):
    obj = PdfWrapper(sample_template_with_dropdown)
    widget = obj.widgets["dropdown_1"]
    choices = ["a", "b", "c"]
    widget.choices = choices
    obj.fill({"dropdown_1": 2}).read()

    # removing the selected choice from the assigned list changes nothing,
    # so new choices without it clear the selection
    choices.pop()
    assert widget.choices == ("a", "b", "c")
    widget.choices = ["x"]
    output = obj.fill({}).read()
    assert obj.data["dropdown_1"] is PdfWrapper(output).data["dropdown_1"] is None

    # nor does reordering the list before the choices are written
    obj = PdfWrapper(sample_template_with_dropdown).fill({"dropdown_1": 1})
    choices = ["bar", "foo"]
    obj.widgets["dropdown_1"].choices = choices
    choices.reverse()
    output = obj.read()
    assert obj.data["dropdown_1"] == PdfWrapper(output).data["dropdown_1"] == 0
    assert PdfWrapper(output).widgets["dropdown_1"].choices == ("bar", "foo")
    assert_widgets_match_output(obj)

    # choices that can't be read raise before the widget changes
    with pytest.raises(ValueError, match="choice 0 must have two items, not 3"):
        obj.widgets["dropdown_1"].choices = [("a", "b", "c")]
    assert obj.widgets["dropdown_1"].choices == ("bar", "foo")
    assert not obj.widgets["dropdown_1"].hooks_to_trigger


def test_assigned_choice_pairs_are_a_snapshot(
    sample_template_with_dropdown, assert_widgets_match_output
):
    obj = PdfWrapper(sample_template_with_dropdown).fill({"dropdown_1": 1})
    pairs = [["Bar", "bar"], ["foo", "foo"]]
    obj.widgets["dropdown_1"].choices = pairs

    # changing an assigned pair changes nothing, and a pair of equal values
    # is a string, as reading the PDF gives it
    pairs[0][1] = "x"
    assert obj.widgets["dropdown_1"].choices == (("Bar", "bar"), "foo")
    output = obj.read()
    assert obj.data["dropdown_1"] == PdfWrapper(output).data["dropdown_1"] == 0
    assert_widgets_match_output(obj)


def test_new_choices_record_pdf_selection(sample_template_with_dropdown):
    obj = PdfWrapper(sample_template_with_dropdown).fill({"dropdown_1": 1})
    widget = obj.widgets["dropdown_1"]
    # "foo" is assigned without filling, and new choices remove and restore
    # the saved "bar", which clears the PDF's selection
    widget.value = 0
    widget.choices = ["foo"]
    widget.choices = ["foo", "bar"]
    output = obj.read()
    assert widget.value == 0
    assert PdfWrapper(output).data["dropdown_1"] is None

    # the PDF holds no selection, so filling writes "bar" again
    widget.value = 1
    assert PdfWrapper(obj.fill({}).read()).data["dropdown_1"] == 1


@pytest.mark.parametrize(
    "operation",
    [
        lambda obj: obj.remove_fields(["test_2"]),
        lambda obj: obj.commit_widget_key_updates(),
    ],
    ids=["remove_fields", "commit_widget_key_updates"],
)
def test_failed_operation_restores_wrapper(
    template_stream, operation, assert_widgets_match_output
):
    obj = PdfWrapper(template_stream)
    obj.widgets["test"].x = 200
    obj.update_widget_key("test", "renamed")
    original = obj.read()
    widgets = dict(obj.widgets)

    with (
        patch("PyPDFForm._lib.wrapper.staging.build_widgets", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        operation(obj)

    assert obj.widgets == widgets
    assert obj.read() == original
    assert_widgets_match_output(obj)

    # the queued rename is kept, so it can still be committed
    obj.commit_widget_key_updates()
    assert "renamed" in obj.widgets
    assert "test" not in obj.widgets
    assert_widgets_match_output(obj)


def _fail_writing(obj, widget):
    # a font the PDF doesn't have makes writing the queued changes fail, which
    # reverts them
    widget.font = "/NoSuchFont"
    with pytest.raises(InvalidInputError):
        obj.read()


@pytest.mark.parametrize("reopen", [False, True], ids=["filled", "read"])
@pytest.mark.parametrize(
    ("template", "key", "filled", "assigned"),
    [
        ("template_stream", "test", "kept", "pending"),
        ("template_stream", "check", True, False),
        ("template_with_radiobutton_stream", "radio_1", 1, 0),
        ("sample_template_with_dropdown", "dropdown_1", 2, 0),
    ],
)
def test_assigning_none_puts_back_pdf_value(
    request, template, key, filled, assigned, reopen, assert_widgets_match_output
):
    # the wrapper read None, while the PDF kept its value, which this wrapper
    # filled, or which it read when it was opened
    obj = PdfWrapper(request.getfixturevalue(template)).fill({key: filled})
    if reopen:
        obj = PdfWrapper(obj.read())
    obj.widgets[key].value = assigned
    obj.widgets[key].value = None

    assert obj.data[key] == filled
    obj.fill({})
    assert obj.data[key] == PdfWrapper(obj.read()).data[key] == filled
    assert_widgets_match_output(obj)


def test_assigning_none_to_field_without_value(template_stream):
    obj = PdfWrapper(template_stream)
    obj.widgets["test"].value = "pending"
    obj.widgets["test"].value = None
    obj.fill({})

    assert obj.data["test"] is PdfWrapper(obj.read()).data["test"] is None


def test_assigning_none_cancels_pending_image(
    sample_template_with_image_field, image_samples
):
    obj = PdfWrapper(sample_template_with_image_field)
    obj.widgets["image_1"].value = os.path.join(image_samples, "sample_image.jpg")
    obj.widgets["image_1"].value = None
    obj.fill({})

    # not drawn, so the field is still there
    assert "image_1" in PdfWrapper(obj.read()).widgets


def test_failed_choices_keep_pdf_selection(sample_template_with_dropdown, monkeypatch):
    obj = PdfWrapper(sample_template_with_dropdown).fill({"dropdown_1": 2})
    error = RuntimeError("injected")

    def fail(*_args):
        raise error

    monkeypatch.setattr(
        "PyPDFForm._lib.operations.style.choices.update_dropdown_choices", fail
    )
    widget = obj.widgets["dropdown_1"]
    # moves the selection, and the one the PDF holds, which a failed write reverts
    widget.choices = ["foobar", "x"]
    with pytest.raises(RuntimeError):
        obj.read()
    monkeypatch.undo()
    widget.value = None

    assert widget.choices == ("foo", "bar", "foobar", " ")
    assert obj.data["dropdown_1"] == PdfWrapper(obj.read()).data["dropdown_1"] == 2


def test_assigning_none_after_new_choices(
    sample_template_with_dropdown, assert_widgets_match_output
):
    # the PDF's selection, "foobar", moves with the choices before they're written
    obj = PdfWrapper(sample_template_with_dropdown).fill({"dropdown_1": 2})
    widget = obj.widgets["dropdown_1"]
    widget.choices = ["foobar", "x"]
    widget.value = 1
    widget.value = None

    assert widget.value == 0
    assert PdfWrapper(obj.read()).data["dropdown_1"] == 0
    assert_widgets_match_output(obj)


def test_assigning_none_after_choices_select_pdf_value(sample_template_with_dropdown):
    # the PDF's value matches no option, so nothing is selected, until new
    # choices have it, which reading the PDF back finds
    with Pdf.open(BytesIO(sample_template_with_dropdown)) as pdf:
        for field in pdf.Root.AcroForm.Fields:
            if str(field.get("/T")) == "dropdown_1":
                field.V = String("zzz")
        stream = save(pdf)
    obj = PdfWrapper(stream)
    widget = obj.widgets["dropdown_1"]
    assert widget.value is None
    widget.choices = ["a", "zzz"]
    obj.read()
    widget.value = 0
    widget.value = None

    assert widget.value == PdfWrapper(obj.read()).data["dropdown_1"] == 1


@pytest.mark.parametrize(
    ("assigned", "expected"),
    [
        # None, the PDF's "foobar", which the new choices moved to 4
        (None, 2),
        # an index of the new choices, as on 6411dc95, is dropped, so the
        # pending selection from before them stays
        (4, 0),
        (1, 0),
    ],
    ids=["none", "moved", "new_option"],
)
def test_failed_write_restores_selection(
    sample_template_with_dropdown, assigned, expected
):
    # the selection stayed an index of the new choices, outside the restored
    # ones, so filling again raised
    obj = PdfWrapper(sample_template_with_dropdown).fill({"dropdown_1": 2})
    widget = obj.widgets["dropdown_1"]
    widget.value = 0
    widget.choices = ["foo", "a", "b", "c", "foobar"]
    widget.value = assigned
    _fail_writing(obj, widget)

    assert widget.choices == ("foo", "bar", "foobar", " ")
    assert widget.value == expected
    assert PdfWrapper(obj.read()).data["dropdown_1"] == 2
    obj.fill({})


def test_failed_write_restores_selection_sharing_export(
    sample_template_with_dropdown,
):
    # matching by export value selected "A" for "B", which the next fill wrote
    obj = PdfWrapper(sample_template_with_dropdown)
    widget = obj.widgets["dropdown_1"]
    widget.choices = [("A", "shared"), ("B", "shared"), "unrelated"]
    obj.fill({"dropdown_1": 1})
    widget.choices = [("A", "shared"), "unrelated"]
    widget.value = None
    _fail_writing(obj, widget)

    assert widget.value == PdfWrapper(obj.read()).data["dropdown_1"] == 1
    obj.fill({})
    assert PdfWrapper(obj.read()).data["dropdown_1"] == 1


def test_failed_write_keeps_pending_selection(sample_template_with_dropdown):
    # the new choices cleared the pending "bar", which came back as the PDF's
    obj = PdfWrapper(sample_template_with_dropdown).fill({"dropdown_1": 2})
    widget = obj.widgets["dropdown_1"]
    widget.value = 1
    widget.choices = ["foobar", "x"]
    _fail_writing(obj, widget)

    assert widget.value == 1
    assert PdfWrapper(obj.fill({}).read()).data["dropdown_1"] == 1


ORIGINAL_CHOICES = ("foo", "bar", "foobar", " ")


@pytest.mark.parametrize(
    ("steps", "choices", "value", "unchanged"),
    [
        ([("value", "temporary option")], ORIGINAL_CHOICES, 2, True),
        ([("value", "a"), ("value", "b")], ORIGINAL_CHOICES, 2, True),
        # choices assigned before or after the option was added are kept
        ([("choices", ["foobar", "x"]), ("value", "a")], ("foobar", "x"), 0, False),
        ([("value", "a"), ("choices", ["foobar", "a"])], ("foobar", "a"), 0, False),
        # even the list the value left, which was dropped
        (
            [("value", "a"), ("choices", [*ORIGINAL_CHOICES, "a"])],
            (*ORIGINAL_CHOICES, "a"),
            2,
            False,
        ),
        # other changes stay queued
        ([("value", "a"), ("font_size", 9)], ORIGINAL_CHOICES, 2, False),
    ],
    ids=[
        "one",
        "two",
        "choices_before",
        "choices_after",
        "same_choices_after",
        "other_change",
    ],
)
def test_assigning_none_cancels_added_options(
    sample_template_with_dropdown, steps, choices, value, unchanged
):
    # the option that a string value added was still written
    obj = PdfWrapper(sample_template_with_dropdown).fill({"dropdown_1": 2})
    output = obj.read()
    widget = obj.widgets["dropdown_1"]
    for name, assigned in steps:
        setattr(widget, name, assigned)
    widget.value = None
    reopened = PdfWrapper(obj.read()).widgets["dropdown_1"]

    assert (widget.choices, widget.value) == (reopened.choices, reopened.value)
    assert (widget.choices, widget.value) == (choices, value)
    assert (obj.read() == output) is unchanged


def test_added_options_written_are_kept(sample_template_with_dropdown):
    # once written, the PDF holds the added option, which None doesn't remove
    obj = PdfWrapper(sample_template_with_dropdown).fill({"dropdown_1": 2})
    widget = obj.widgets["dropdown_1"]
    widget.value = "added"
    obj.read()
    widget.value = None

    assert widget.choices == (*ORIGINAL_CHOICES, "added")
    assert widget.value == PdfWrapper(obj.read()).data["dropdown_1"] == 2


def test_failed_write_after_written_none(sample_template_with_dropdown):
    # None with new choices was written, so it doesn't decide a later rollback
    obj = PdfWrapper(sample_template_with_dropdown).fill({"dropdown_1": 2})
    widget = obj.widgets["dropdown_1"]
    widget.choices = ["foo", "bar", "foobar", " ", "x"]
    widget.value = None
    obj.read()
    widget.value = 1
    widget.choices = ["foobar", "x"]
    _fail_writing(obj, widget)

    assert widget.value == 1


@pytest.mark.parametrize(
    ("explicit", "expected"),
    [
        # the cancelled option's choices change kept the selection before it,
        # 2, which the failed read restored over the 1 assigned since
        (False, 1),
        # explicit new choices are still queued, so the rollback discards them
        # and the 1 assigned since, which referred to them
        (True, 2),
    ],
    ids=["only_cancelled", "explicit_queued"],
)
def test_failed_write_after_cancelled_option(
    sample_template_with_dropdown, explicit, expected
):
    obj = PdfWrapper(sample_template_with_dropdown).fill({"dropdown_1": 2})
    widget = obj.widgets["dropdown_1"]
    if explicit:
        widget.choices = [*ORIGINAL_CHOICES, "x"]
    widget.value = "temporary option"
    widget.value = None
    widget.value = 1
    _fail_writing(obj, widget)

    assert widget.choices == ORIGINAL_CHOICES
    assert widget.value == expected
    assert PdfWrapper(obj.fill({}).read()).data["dropdown_1"] == expected


@pytest.mark.parametrize("failure", ["_egress", "_choose_version"])
def test_failed_read_keeps_queued_edits(
    template_stream, sample_font_stream, failure, assert_widgets_match_output
):
    form = PdfWrapper(template_stream).register_font("custom", sample_font_stream)
    widget = form.widgets["test"]
    widget.font = "custom"
    widget.font_size = 17
    widget.value = "pending"
    form.update_widget_key("test", "renamed")
    before = vars(form)["_stream"]
    graph = field_graph(form)
    state = widget.save_state()

    with (
        patch.object(PdfWrapper, failure, side_effect=RuntimeError("injected")),
        pytest.raises(RuntimeError, match="injected"),
    ):
        form.read()

    assert vars(form)["_stream"] is before
    assert field_graph(form) is graph
    assert form.widgets["test"] is widget
    assert widget.save_state() == state
    output = form.read()
    assert form.widgets["test"] is widget
    assert not widget.hooks_to_trigger
    reopened = PdfWrapper(output).widgets["test"]
    assert reopened.font_size == 17
    assert reopened.font == widget.font == vars(form)["_available_fonts"]["custom"]
    assert widget.value == "pending"
    form.commit_widget_key_updates().fill({})
    assert form.data["renamed"] == "pending"
    assert_widgets_match_output(form)


@pytest.mark.parametrize("failure", ["short", "exception"])
def test_failed_stream_write_keeps_selection(sample_template_with_dropdown, failure):
    form = PdfWrapper(sample_template_with_dropdown).fill({"dropdown_1": 1})
    widget = form.widgets["dropdown_1"]
    widget.choices = ["bar", "foo"]
    state = widget.save_state()
    before = vars(form)["_stream"]
    dest = BytesIO()
    write = dest.write

    def partial(content):
        count = write(content[:10])
        if failure == "exception":
            message = "injected"
            raise OSError(message)
        return count

    with (
        patch.object(dest, "write", partial),
        pytest.raises(OutputError, match="injected|incomplete"),
    ):
        form.write(dest)

    assert len(dest.getvalue()) == 10
    assert vars(form)["_stream"] is before
    assert form.widgets["dropdown_1"] is widget
    assert widget.save_state() == state
    retry = BytesIO()
    assert form.write(retry) is form
    assert not widget.hooks_to_trigger
    assert PdfWrapper(retry.getvalue()).data["dropdown_1"] == widget.value == 0


def test_failed_read_keeps_script_for_retry(template_stream):
    form = PdfWrapper(template_stream)
    script = StringIO("app.alert('retry');")
    form.widgets["test"].on_focused_javascript = script
    with (
        patch.object(PdfWrapper, "_egress", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        form.read()

    assert script.tell() == 0
    with Pdf.open(BytesIO(form.read())) as pdf:
        field = next(a for a in pdf.pages[0].Annots if str(a.T) == "test")
        assert str(field.AA.Fo.JS) == script.getvalue()


@pytest.mark.parametrize(
    ("failure", "operation"),
    [
        pytest.param(
            "style.set_title",
            lambda pdf: setattr(pdf, "title", "Updated"),
            id="title",
        ),
        pytest.param(
            "acro_js.set_on_open_javascript",
            lambda pdf: setattr(pdf, "on_open_javascript", "app.alert(1);"),
            id="script",
        ),
        pytest.param(
            "version.get_required_version",
            lambda pdf: pdf.change_version("1.2"),
            id="version",
        ),
        pytest.param(
            "coordinate.generate_coordinate_grid",
            lambda pdf: pdf.generate_coordinate_grid(),
            id="grid",
        ),
        pytest.param(
            "annotation.create_annotations",
            lambda pdf: pdf.annotate([Annotations.TextAnnotation(1, 10, 10)]),
            id="annotation",
        ),
        pytest.param(
            "draw.merge_watermarks_with_pdf",
            lambda pdf: pdf.draw([RawElements.RawText("text", 1, 10, 10)]),
            id="draw",
        ),
        pytest.param(
            "staging.build_widgets",
            lambda pdf: pdf.bulk_create_fields([Fields.TextField("added", 1, 10, 10)]),
            id="create",
        ),
        pytest.param(
            "staging.build_widgets",
            lambda pdf: pdf.remove_fields(["test_2"]),
            id="remove",
        ),
        pytest.param(
            "staging.build_widgets",
            lambda pdf: pdf.commit_widget_key_updates(),
            id="rename",
        ),
        pytest.param("fill.fill", lambda pdf: pdf.fill({}), id="fill"),
    ],
)
def test_mutation_retry(
    template_stream, failure, operation, assert_widgets_match_output
):
    form = PdfWrapper(template_stream)
    widget = form.widgets["test"]
    widget.font_size = 17
    widget.value = "pending"
    script = StringIO("app.alert('retry');")
    widget.on_focused_javascript = script
    form.update_widget_key("test", "renamed")
    state = widget.save_state()
    before = vars(form)["_stream"]
    version = vars(form)["_version"]
    graph = field_graph(form)

    with (
        patch(
            f"PyPDFForm._lib.wrapper.{failure}",
            side_effect=RuntimeError("injected"),
        ),
        pytest.raises(RuntimeError, match="injected"),
    ):
        operation(form)

    assert vars(form)["_stream"] is before
    assert vars(form)["_version"] == version
    assert field_graph(form) is graph
    assert form.widgets["test"] is widget
    assert widget.save_state() == state
    assert script.tell() == 0

    operation(form)
    if "test" in form.widgets:
        assert form.widgets["test"] is widget
        form.commit_widget_key_updates()
    assert not form.widgets["renamed"].hooks_to_trigger
    form.fill({})
    assert form.data["renamed"] == "pending"
    assert form.widgets["renamed"].font_size == 17
    assert_widgets_match_output(form)
    with Pdf.open(BytesIO(form.read())) as pdf:
        field = next(a for a in pdf.pages[0].Annots if str(a.get("/T")) == "renamed")
        assert str(field.AA.Fo.JS) == script.getvalue()


def test_registration_retry(template_stream, sample_font_stream):
    form = PdfWrapper(template_stream)
    widget = form.widgets["test"]
    widget.font_size = 17
    before = vars(form)["_stream"]
    state = widget.save_state()
    with (
        patch(
            "PyPDFForm._lib.wrapper.font.register_font_acroform",
            side_effect=RuntimeError,
        ),
        pytest.raises(RuntimeError),
    ):
        form.register_font("custom", sample_font_stream)

    assert vars(form)["_stream"] is before
    assert form.widgets["test"] is widget
    assert widget.save_state() == state
    assert not vars(form)["_available_fonts_loaded"]
    assert not vars(form)["_available_fonts"]
    assert not vars(form)["_font_register_events"]
    assert not vars(form)["_font_resources"]
    assert not vars(form)["_fonts_without_metrics"]
    form.register_font("custom", sample_font_stream)
    widget.font = "custom"
    reopened = PdfWrapper(form.read()).widgets["test"]
    assert reopened.font == widget.font
    assert reopened.font_size == 17


def test_failed_font_lookup_discards_batch(template_stream):
    form = PdfWrapper(template_stream)
    before = vars(form)["_stream"]
    widget = form.widgets["test"]
    original = widget.font, widget.font_size
    widget.font = "Courier"
    widget.font_size = 17
    with (
        patch(
            "PyPDFForm._lib.wrapper.staging.get_all_available_fonts",
            side_effect=RuntimeError,
        ),
        pytest.raises(RuntimeError),
    ):
        form.title = "Updated"

    assert vars(form)["_stream"] is before
    assert form.widgets["test"] is widget
    assert (widget.font, widget.font_size) == original
    assert not widget.hooks_to_trigger
    assert not vars(form)["_available_fonts_loaded"]
    form.title = "Updated"
    assert PdfWrapper(form.read()).title == "Updated"


def test_retry_after_consuming_nonseekable_script(template_stream):
    form = PdfWrapper(template_stream)
    script = StringIO("app.alert(1);")
    form.widgets["test"].on_focused_javascript = script
    with (
        patch.object(script, "seek", side_effect=OSError),
        patch("PyPDFForm._lib.wrapper.style.set_title", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        form.title = "Updated"

    script.close()
    form.title = "Updated"
    with Pdf.open(BytesIO(form.read())) as pdf:
        field = next(a for a in pdf.pages[0].Annots if str(a.T) == "test")
        assert str(field.AA.Fo.JS) == "app.alert(1);"


@pytest.mark.parametrize(
    ("module", "name"),
    [
        pytest.param("style", "title", id="title"),
        pytest.param("acro_js", "on_open_javascript", id="on_open_javascript"),
    ],
)
def test_failed_getter_keeps_queued_edits(template_stream, module, name):
    form = PdfWrapper(template_stream)
    setattr(form, name, "example")
    widget = form.widgets["test"]
    widget.font_size = 17
    before = vars(form)["_stream"]
    state = widget.save_state()
    with (
        patch(f"PyPDFForm._lib.wrapper.{module}.get_{name}", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        getattr(form, name)

    assert vars(form)["_stream"] is before
    assert form.widgets["test"] is widget
    assert widget.save_state() == state
    assert getattr(form, name) == "example"
    assert not widget.hooks_to_trigger
    assert PdfWrapper(vars(form)["_stream"]).widgets["test"].font_size == 17
