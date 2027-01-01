"""
Apply the widget property hooks that styling queues, such as a new font or
size, to the widget annotations of a PDF.

Each widget queues hooks when its properties change, and `trigger_widget_hooks`
runs them, then removes or empties the appearances that they change, and moves
the selection of each dropdown whose choices changed. Each hook is a function
of `text`, `fields`, `choices` or `acro_js`, named as the widget queues it.
"""

from collections.abc import Mapping
from types import ModuleType
from typing import NamedTuple, cast, get_args

from pypdf import PdfWriter
from pypdf.generic import DictionaryObject

from ...backends.pypdf.adapter import (
    edit_pdf,
    get_dictionary,
    get_entry,
    read_pdf,
    write_pdf,
)
from ...core.constants import CHOICES_HOOK, COMB, DEFAULT_APPEARANCE_HOOKS, MULTILINE
from ...core.errors import (
    PyPDFFormError,
    UnsupportedFeatureValueError,
    field_label,
    name_field,
    naming_field,
)
from ...core.pdf_names import AcroForm, Annots, Ff, V
from ...core.rules.sequences import Choice
from ...model.widgets import WidgetType
from ...model.widgets.base import PropertyHook
from ...model.widgets.dropdown import Dropdown
from ...model.widgets.text import Text
from ...pdf.fields.keys import get_widget_field, get_widget_key
from ...pdf.fields.properties import (
    get_dropdown_choices,
    get_field_rect,
    get_text_field_alignment,
    get_text_field_max_length,
    get_text_field_style,
)
from ...pdf.fields.types import check_field_flag, get_widget_type, parse_field_flags
from ...pdf.fields.values import (
    clear_variable_text,
    get_selected_option,
    read_dropdown,
    remove_appearance,
)
from .. import acro_js
from . import choices as choice_hooks
from . import fields, text
from .choices import move_dropdown_selection

# widget property hooks that can change how a text field or dropdown is drawn,
# so its appearance (/AP) no longer matches and is removed when they do
_APPEARANCE_HOOKS = DEFAULT_APPEARANCE_HOOKS | frozenset(
    {
        "update_text_field_alignment",
        "update_text_field_multiline",
        "update_text_field_comb",
        "update_text_field_max_length",
        CHOICES_HOOK,
        "update_field_width",
        "update_field_height",
    }
)

# the module that defines each widget property hook; a hook is looked up by
# its name when it runs, so a patch on that module takes effect
HOOK_MODULES: dict[str, ModuleType] = {
    name: module
    for module in (text, fields, choice_hooks, acro_js)
    for literal in get_args(PropertyHook)
    for name in get_args(literal)
    if getattr(vars(module).get(name), "__module__", None) == module.__name__
}


class _HookTarget(NamedTuple):
    """A resolved PDF annotation and the widget whose hooks apply to it."""

    annot: DictionaryObject
    key: str | None
    widget: WidgetType
    drawn: tuple | None


class _Selection(NamedTuple):
    """One field's last annotation, selection and ordered choice replacements."""

    annot: DictionaryObject
    key: str | None
    before: Dropdown
    choices: list[tuple[Choice, ...]]


class ClearedSelection(NamedTuple):
    """
    A dropdown field whose cleared selection still inherits a value.

    `trigger_widget_hooks` collects one, instead of raising, for an operation
    that can give the field a value of its own or remove it.

    Attributes:
        name (str): The field's full name.
        key (str | None): The key of the widget the hook ran for.
        read (bool): Whether the field's widget is the one its key gives
            access to, as the wrapper reads it.
        error (ValueError): The error to raise if the field still inherits
            its value after the operation, which names the field.
    """

    name: str
    key: str | None
    read: bool
    error: ValueError


def check_cleared_selections(pdf: bytes, cleared: list[ClearedSelection]) -> None:
    """
    Raises for a dropdown field whose cleared selection still inherits a value.

    A field still inherits one when a dropdown widget with its full name is
    on a page and the field has no value (V) of its own; the operation
    otherwise gave it one or removed it. Other annotations, such as notes
    with the same `/T`, are not widgets, as for the wrapper. The PDF is
    read once for all the fields.

    Args:
        pdf (bytes): The PDF after the operation that collected `cleared`.
        cleared (list[ClearedSelection]): Each field the operation could
            give a value of its own or remove.

    Raises:
        ValueError: The error of the first field that still inherits a value,
            which names the field.
    """
    if not cleared:
        return

    inheriting = set()
    for page in read_pdf(pdf).pages:
        for annot in page.get(Annots, []):
            annot = cast("DictionaryObject", annot.get_object())
            if (
                get_widget_type(annot) is Dropdown
                and get_entry(get_widget_field(annot), V) is None
            ):
                inheriting.add(get_widget_key(annot, True))

    for each in cleared:
        if each.name in inheriting:
            raise each.error


def trigger_widget_hooks(
    pdf: bytes,
    widgets: Mapping[str | None, WidgetType],
    use_full_widget_name: bool,
    generate_appearance_streams: bool = False,
    cleared: list[ClearedSelection] | None = None,
) -> bytes:
    """
    Triggers widget hooks to apply dynamic changes to PDF form fields.

    This function iterates through the annotations on each page of the PDF and,
    if a widget is associated with an annotation and has hooks to trigger,
    it executes those hooks. Only annotations that `get_widget_type` reads as
    widgets of the widget's type, as `build_widgets` does, are changed, so
    another annotation with the same `/T`, such as a note, keeps its entries,
    and so does a field of another type with the same short name, such as a
    checkbox with the short name of a radio group, as for filling. Hooks are
    functions of `text`, `fields`, `choices` and `acro_js`, looked up by
    name when they run, that
    modify the annotation dictionary, allowing for dynamic changes to the form field's
    appearance or behavior. Hooks that change the default appearance also get
    the AcroForm dictionary, for its default. The widgets of a dropdown field
    share its selection, so it moves once, after every hook has run, as
    `_move_selections` describes. A text field or dropdown
    annotation whose hooks change how it is drawn, such as its font,
    alignment, choices, or size, as `_get_drawn_state` reads it, loses its
    appearance, as `remove_appearance` describes. Each annotation is read
    before any hook runs and again after all of them, since the widgets of a
    field share the entries that its hooks change, such as `/Q` on the field.
    A change to the value the PDF already has, or to its position, flags,
    tooltip, or JavaScript, keeps it. When appearance streams are generated,
    a change that keeps the annotation's size empties the value its
    appearance draws instead, as `clear_variable_text` describes, so the
    generator draws it again.
    Annotations of other types keep theirs, since their appearances hold
    their states. Widget hook queues are left
    unchanged, so the caller can clear them once the modified PDF is returned,
    or revert them if a hook or writing the PDF raises.

    Args:
        pdf (bytes): The PDF file data as bytes.
        widgets (Mapping[str | None, WidgetType]): Widgets and their hooks by field name.
        use_full_widget_name (bool): Whether to use the full widget name when
            looking up widgets in the widgets dictionary.
        generate_appearance_streams (bool): Whether appearance streams are
            generated, which draw in the appearances of text fields and
            dropdowns that keep their size. Defaults to False.
        cleared (list[ClearedSelection] | None): Where to collect one for
            each dropdown field whose cleared selection still inherits a value,
            instead of raising, so the operation reading the PDF can give the
            field a value of its own or remove it. Defaults to None, which
            raises.

    Returns:
        bytes: The modified PDF data as bytes, with the widget hooks applied.
    """
    output = edit_pdf(pdf)
    apply_widget_hooks(
        output, widgets, use_full_widget_name, generate_appearance_streams, cleared
    )
    return write_pdf(output)


def apply_widget_hooks(
    output: PdfWriter,
    widgets: Mapping[str | None, WidgetType],
    use_full_widget_name: bool,
    generate_appearance_streams: bool,
    cleared: list[ClearedSelection] | None,
) -> None:
    """Apply the queued hooks to a working writer without serializing it."""
    acroform = get_dictionary(output.root_object, AcroForm) or DictionaryObject()
    targets = _find_hook_targets(output, widgets, use_full_widget_name, acroform)
    selections = _read_selections(targets)

    for annot, key, widget, _ in targets:
        with naming_field(field_label(key, widget)):
            for hook, value in widget.hooks_to_trigger:
                function = getattr(HOOK_MODULES[hook], hook)
                if hook in DEFAULT_APPEARANCE_HOOKS:
                    function(annot, value, acroform)
                else:
                    function(annot, value)

    _move_selections(selections, targets, cleared)

    for annot, key, widget, before in targets:
        if before is None:
            continue
        with naming_field(field_label(key, widget)):
            after = _get_drawn_state(annot, acroform)
        _update_drawn_appearance(annot, before, after, generate_appearance_streams)


def _update_drawn_appearance(
    annot: DictionaryObject,
    before: tuple,
    after: tuple,
    generate_appearance_streams: bool,
) -> None:
    """
    Updates the appearance of a text field or dropdown after its hooks ran.

    An appearance that draws what it drew before is kept. Otherwise, it is
    removed, as `remove_appearance` describes, or, when appearance streams
    are generated and its size is the same, its value is emptied, as
    `clear_variable_text` describes, so the generator draws it again in the
    old appearance, which has the old size.

    Args:
        annot (DictionaryObject): The widget annotation.
        before (tuple): What it drew before the hooks ran, as
            `_get_drawn_state` reads it.
        after (tuple): What it draws after the hooks ran.
        generate_appearance_streams (bool): Whether appearance streams are
            generated.
    """
    if before == after:
        return
    if generate_appearance_streams and before[0] == after[0]:
        clear_variable_text(annot)
    else:
        remove_appearance(annot)


def _find_hook_targets(
    output: PdfWriter,
    widgets: Mapping[str | None, WidgetType],
    use_full_widget_name: bool,
    acroform: DictionaryObject,
) -> list[_HookTarget]:
    """Find the annotations that queued hooks change, in page order.

    Args:
        output (PdfWriter): The working writer.
        widgets (Mapping[str | None, WidgetType]): The widgets by key.
        use_full_widget_name (bool): Whether widgets are keyed by full name.
        acroform (DictionaryObject): The AcroForm, or an empty dictionary.

    Returns:
        list[_HookTarget]: Each annotation with its key, its widget and, for
            a drawn field whose appearance a hook changes, its drawn state
            before any hook runs.
    """
    targets: list[_HookTarget] = []
    for page in output.pages:
        for annot in page.get(Annots, []):
            annot = cast("DictionaryObject", annot.get_object())
            key = get_widget_key(annot, use_full_widget_name)

            widget = widgets.get(key)
            if widget is None or not widget.hooks_to_trigger:
                continue

            # only the widgets the key gives access to, so not another
            # annotation with the same /T, such as a note, or a field of
            # another type with the same short name
            if get_widget_type(annot) is not type(widget):
                continue
            widget_type = type(widget)

            drawn = widget_type in (Text, Dropdown) and any(
                hook in _APPEARANCE_HOOKS for hook, _ in widget.hooks_to_trigger
            )
            # read before any hook runs, since the widgets of a field share
            # the entries that a hook changes on the field
            with naming_field(field_label(key, widget)):
                before = _get_drawn_state(annot, acroform) if drawn else None
            targets.append(_HookTarget(annot, key, widget, before))
    return targets


def _read_selections(targets: list[_HookTarget]) -> dict[int, _Selection]:
    """
    Reads the selection of each dropdown field whose widgets get new choices.

    The selection is read before any hook runs, through the field's last
    widget, as the wrapper reads it.

    Args:
        targets (list[_HookTarget]): The `(annot, key, widget, drawn state)` of each
            widget with queued hooks, in page order.

    Returns:
        dict[int, _Selection]: The `(annot, key, selection, choices)` of each field, by the
            `id` of the field: its last widget, the widget's key, the options
            and selection as `read_dropdown` reads them, and each list of new
            choices in order.
    """
    selections: dict[int, _Selection] = {}
    for annot, key, widget, _ in targets:
        choices = [
            update[1] for update in widget.hooks_to_trigger if update[0] == CHOICES_HOOK
        ]
        # only dropdowns queue choices, and their targets are dropdowns
        if choices:
            with naming_field(field_label(key, widget)):
                selection = read_dropdown(annot)
            selections[id(get_widget_field(annot))] = _Selection(
                annot, key, selection, choices
            )

    return selections


def _move_selections(
    selections: dict[int, _Selection],
    targets: list[_HookTarget],
    cleared: list[ClearedSelection] | None,
) -> None:
    """
    Moves the selection of each dropdown field once, as `move_dropdown_selection` does.

    The widgets of a field share its selection, so it moves once, after every
    hook has run. An error names the field, including one collected in
    `cleared`.

    Args:
        selections (dict[int, _Selection]): The fields, as `_read_selections` returns them.
        targets (list[_HookTarget]): The widgets with queued hooks, in page order.
        cleared (list[ClearedSelection] | None): Where to collect one for
            a field whose cleared selection still inherits a value, or None to
            raise.

    Raises:
        InvalidOperationError: If a cleared selection still inherits a value,
            without `cleared`. It is also a `ValueError`.
        UnsupportedFeatureError: If the `/Parent` chain has a cycle before
            one is found, without `cleared`. It is also a `ValueError`.
    """
    # the widget each key gives access to, the last, as the wrapper reads it
    read_by_key = {key: annot for annot, key, _, _ in targets}
    widget_by_key = {key: widget for _, key, widget, _ in targets}
    for annot, key, before, choices in selections.values():
        try:
            move_dropdown_selection(annot, before, choices)
        except ValueError as error:
            if isinstance(error, PyPDFFormError):
                name_field(error, field_label(key, widget_by_key[key]))
            if cleared is None:
                raise
            cleared.append(
                ClearedSelection(
                    get_widget_key(annot, True), key, read_by_key[key] is annot, error
                )
            )


def _get_drawn_state(annot: DictionaryObject, acroform: DictionaryObject) -> tuple:
    """
    Reads what the appearance of a text field or dropdown draws.

    This is its size, font, font size, and font color, alignment, multiline
    and comb flags, maximum length, options, and a dropdown's selected
    option, which new choices can move or clear, read as reopening the PDF
    reads them, so a hook that sets the value the PDF already has changes
    none of them. The multiline and comb flags are the field's, as
    `get_field_flags` reads them, and those of a separate widget's own
    flags, as `_get_widget_drawn_flags` describes.

    Args:
        annot (DictionaryObject): The widget annotation.
        acroform (DictionaryObject): The AcroForm dictionary, for its default
            appearance.

    Returns:
        tuple: The entries, starting with the size, to compare before and
            after hooks are applied.
    """
    size = get_field_rect(annot)[2:]
    return (
        size,
        get_text_field_style(annot, acroform),
        get_text_field_alignment(annot),
        check_field_flag(annot, MULTILINE),
        check_field_flag(annot, COMB),
        _get_widget_drawn_flags(annot),
        get_text_field_max_length(annot),
        get_dropdown_choices(annot),
        get_selected_option(annot) if get_widget_type(annot) is Dropdown else None,
    )


def _get_widget_drawn_flags(annot: DictionaryObject) -> int | None:
    """
    Reads the multiline and comb bits of a separate widget's own flags.

    PyPDFForm reads the field's flags, as `get_field_flags` describes, but
    qpdf and MuPDF read a separate widget's own flags (`/Ff`) first, so an
    appearance can have been drawn with them, and a flag hook changes both,
    as `update_field_flag` describes. So a change of these bits alone still
    redraws the widget. A widget merged with its field has no flags of its
    own apart from the field's, so it reads as 0, as a separate widget
    without flags does. Flags that aren't a number read as None. They can't
    change, since changing a flag of such a widget raises, so they compare
    equal before and after the hooks, and the other hooks still apply.

    Args:
        annot (DictionaryObject): The widget annotation.

    Returns:
        int | None: The widget's own multiline and comb bits, 0 for a widget
            merged with its field, or None when its flags aren't a number.
    """
    if get_widget_field(annot) is annot:
        return 0
    try:
        return parse_field_flags(get_entry(annot, Ff)) & (MULTILINE | COMB)
    except UnsupportedFeatureValueError:
        return None
