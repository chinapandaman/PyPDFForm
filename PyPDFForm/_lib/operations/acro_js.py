"""
Embed JavaScript in a PDF: the widget property hooks that set the scripts a
field runs on hover, mouse press and release, focus, and blur, and the script
that the PDF runs when it opens.
"""

from typing import TextIO, cast

from pypdf.generic import DictionaryObject, NameObject, StreamObject, TextStringObject

from ..backends.pypdf.adapter import (
    edit_pdf,
    get_dictionary,
    get_entry,
    read_pdf,
    reading_pdf,
    write_pdf,
)
from ..core.inputs import fp_or_f_obj_or_f_content_to_content
from ..core.pdf_names import (
    AA,
    JS,
    Action,
    Bl,
    D,
    E,
    Fo,
    JavaScript,
    OpenAction,
    S,
    Type,
    U,
    X,
)
from ..pdf.fields.values import decode_text_stream


def _update_field_javascript(
    annot: DictionaryObject, trigger_event: str, val: str | TextIO
) -> None:
    """
    Updates a specific JavaScript action for a form field annotation.

    This internal helper function adds or updates a JavaScript action in the
    annotation's additional actions dictionary (AA) for a specific trigger event.
    The JavaScript value can be literal code, a path, or a readable object; it is
    normalized to string content before being written.

    Args:
        annot (DictionaryObject): The annotation dictionary for the form field.
        trigger_event (str): The event that triggers the JavaScript action
            (e.g., E for enter, X for exit, D for down, U for up, Fo for focus, Bl for blur).
        val (str | TextIO): The JavaScript code to execute. Can be a string
            containing the code or a file-like object/path to a file containing the code.
    """
    if AA not in annot:
        annot[NameObject(AA)] = DictionaryObject()

    actions = cast("DictionaryObject", annot[AA])
    action = DictionaryObject()
    actions[NameObject(trigger_event)] = action
    action[NameObject(Type)] = NameObject(Action)
    action[NameObject(S)] = NameObject(JavaScript)
    action[NameObject(JS)] = TextStringObject(fp_or_f_obj_or_f_content_to_content(val))


def update_field_on_hovered_over_javascript(
    annot: DictionaryObject, val: str | TextIO
) -> None:
    """
    Updates the JavaScript action triggered when the mouse enters the field area.

    This function sets the 'E' (Enter) entry in the annotation's additional actions
    dictionary, specifying JavaScript code to execute when the cursor enters the field.

    Args:
        annot (DictionaryObject): The annotation dictionary for the form field.
        val (str | TextIO): The JavaScript code to execute.
    """
    _update_field_javascript(annot, E, val)


def update_field_on_hovered_off_javascript(
    annot: DictionaryObject, val: str | TextIO
) -> None:
    """
    Updates the JavaScript action triggered when the mouse exits the field area.

    This function sets the 'X' (Exit) entry in the annotation's additional actions
    dictionary, specifying JavaScript code to execute when the cursor leaves the field.

    Args:
        annot (DictionaryObject): The annotation dictionary for the form field.
        val (str | TextIO): The JavaScript code to execute.
    """
    _update_field_javascript(annot, X, val)


def update_field_on_mouse_pressed_javascript(
    annot: DictionaryObject, val: str | TextIO
) -> None:
    """
    Updates the JavaScript action triggered when the mouse button is pressed down inside the field.

    This function sets the 'D' (Down) entry in the annotation's additional actions
    dictionary, specifying JavaScript code to execute when the mouse button is pressed.

    Args:
        annot (DictionaryObject): The annotation dictionary for the form field.
        val (str | TextIO): The JavaScript code to execute.
    """
    _update_field_javascript(annot, D, val)


def update_field_on_mouse_released_javascript(
    annot: DictionaryObject, val: str | TextIO
) -> None:
    """
    Updates the JavaScript action triggered when the mouse button is released inside the field.

    This function sets the 'U' (Up) entry in the annotation's additional actions
    dictionary, specifying JavaScript code to execute when the mouse button is released.

    Args:
        annot (DictionaryObject): The annotation dictionary for the form field.
        val (str | TextIO): The JavaScript code to execute.
    """
    _update_field_javascript(annot, U, val)


def update_field_on_focused_javascript(
    annot: DictionaryObject, val: str | TextIO
) -> None:
    """
    Updates the JavaScript action triggered when the field receives input focus.

    This function sets the 'Fo' (Focus) entry in the annotation's additional actions
    dictionary, specifying JavaScript code to execute when the field gains focus.

    Args:
        annot (DictionaryObject): The annotation dictionary for the form field.
        val (str | TextIO): The JavaScript code to execute.
    """
    _update_field_javascript(annot, Fo, val)


def update_field_on_blurred_javascript(
    annot: DictionaryObject, val: str | TextIO
) -> None:
    """
    Updates the JavaScript action triggered when the field loses input focus.

    This function sets the 'Bl' (Blur) entry in the annotation's additional actions
    dictionary, specifying JavaScript code to execute when the field loses focus.

    Args:
        annot (DictionaryObject): The annotation dictionary for the form field.
        val (str | TextIO): The JavaScript code to execute.
    """
    _update_field_javascript(annot, Bl, val)


@reading_pdf()
def get_on_open_javascript(pdf: bytes) -> str | None:
    """
    Retrieves the JavaScript configured to run when a PDF is opened.

    Reads the script from a text string or text stream in a JavaScript
    `/OpenAction`, resolving indirect references.

    Args:
        pdf (bytes): The PDF stream to inspect for a document-open action.

    Returns:
        str | None: The script, or None if absent or unreadable.
    """
    if not pdf:
        return None
    action = get_dictionary(read_pdf(pdf).root_object, OpenAction)
    if action is None or get_entry(action, S) != JavaScript:
        return None

    script = get_entry(action, JS)
    if isinstance(script, StreamObject):
        script = decode_text_stream(script)
    return script if isinstance(script, TextStringObject) else None


def set_on_open_javascript(pdf: bytes, script: str) -> bytes:
    """
    Sets a PDF's document-open action to execute JavaScript.

    The script is written to the document catalog as a JavaScript
    `/OpenAction`, replacing any existing document-open action. An action is
    written even when `script` is empty.

    Args:
        pdf (bytes): The PDF stream whose document-open action should be set.
        script (str): JavaScript to execute when the PDF is opened.

    Returns:
        bytes: The PDF stream containing the JavaScript `/OpenAction`.
    """
    writer = edit_pdf(pdf)

    open_action = DictionaryObject()
    open_action[NameObject(S)] = NameObject(JavaScript)
    open_action[NameObject(JS)] = TextStringObject(script)

    writer.root_object.update({NameObject(OpenAction): open_action})

    return write_pdf(writer)
