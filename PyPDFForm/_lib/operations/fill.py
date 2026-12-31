"""
Module containing functions to fill PDF forms.

This module provides the core functionality for filling PDF forms programmatically.
It includes functions for handling various form field types, such as text fields,
checkboxes, radio buttons, dropdowns, images, and signature images, which a
signature field with `draw_on_page` draws. A digital ID signs a signature
field after filling, as `sign_field` describes. The module also supports making
the filled form read-only to prevent further modifications.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from io import BytesIO
from itertools import pairwise
from typing import Any, TypedDict, cast

from pypdf import PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, NameObject

from ..appearance.image_button import build_icon, show_icon
from ..backends.images import get_draw_image_resolutions, get_image_dimensions
from ..backends.pypdf.adapter import add_object, field_writer, get_array, write_pdf
from ..core.errors import (
    InvalidInputError,
    UnsupportedFeatureValueError,
    field_label,
    translating,
)
from ..core.inputs import get_position, readable, set_position
from ..core.pdf_names import Annots, Fields, Kids, Parent, T
from ..model.widgets import WidgetType
from ..model.widgets.checkbox import Checkbox
from ..model.widgets.dropdown import Dropdown
from ..model.widgets.image import Image
from ..model.widgets.radio import Radio
from ..model.widgets.signature import Signature
from ..model.widgets.text import Text
from ..pdf.fields.detach import detach_field
from ..pdf.fields.graph import FieldGraph, WidgetOccurrence
from ..pdf.fields.types import get_widget_type
from ..pdf.fields.values import (
    get_on_state,
    is_unchanged,
    update_checkbox_value,
    update_dropdown_value,
    update_radio_value,
    update_text_value,
)
from .draw import create_watermarks_and_draw, merge_watermarks_with_pdf
from .style.fields import update_field_readonly


class _ImagePlacement(TypedDict):
    """Decoded image input and its rectangle on the target page."""

    stream: bytes
    x: float
    y: float
    width: float
    height: float


@dataclass
class ImageReads:
    """The images that one fill reads, and where their readers started.

    Each key's image is read once, so a file object supplied for a field with
    several widgets fills all of them. The caller keeps it, so a fill that
    fails can move the readers back, as `rewind` describes.

    Attributes:
        streams (dict[str | None, bytes]): The image read for each key.
        positions (dict[int, tuple[Any, Any]]): Each reader that was read, by
            its id, and its position before it was read, as `get_position`
            gives it.
        given (dict[int, bytes]): What each reader gave the first time it was
            read, by its id, whichever key it was read for.
    """

    streams: dict[str | None, bytes] = dataclass_field(default_factory=dict)
    positions: dict[int, tuple[Any, Any]] = dataclass_field(default_factory=dict)
    given: dict[int, bytes] = dataclass_field(default_factory=dict)

    def read(self, key: str | None, middleware: Signature | Image) -> bytes:
        """Reads the image supplied for a key, the first time it is needed.

        Args:
            key (str | None): The key of the field.
            middleware (Signature | Image): The widget, which has a value.

        Returns:
            bytes: The image.

        Raises:
            InvalidInputError: If the image can't be read, as
                `signature_image_handler` describes.
        """
        if key not in self.streams:
            value = middleware.value
            is_reader = readable(value)
            if is_reader and id(value) not in self.positions:
                self.positions[id(value)] = (value, get_position(value))
            with translating(
                InvalidInputError, field_label(middleware.name, middleware)
            ):
                self.streams[key] = cast("bytes", middleware.stream)
            if is_reader:
                self.given.setdefault(id(value), self.streams[key])
        return self.streams[key]

    def rewind(self, widgets: Mapping[str | None, WidgetType]) -> None:
        """Moves each reader that was read back to where it started.

        It is for a fill that failed, once the widgets are restored, so the
        fill can be tried again. A reader that can't be moved back, such as a
        pipe, can't be read again, so each image or signature widget whose
        value it is gets what it gave, in a new reader of its own, also when
        the fill read it for another key.

        Args:
            widgets (Mapping[str | None, WidgetType]): The widgets, by key.
        """
        moved = {
            each
            for each, (value, position) in self.positions.items()
            if set_position(value, position)
        }
        for widget in widgets.values():
            if not isinstance(widget, Signature):
                continue
            each = id(widget.value)
            if each in self.given and each not in moved:
                widget.__dict__["_value"] = BytesIO(self.given[each])


@dataclass
class FillImages:
    """The images of one fill.

    An image field's widgets share the icon built from its image.

    Attributes:
        writer (PdfWriter): The writer that `fill` changes, which owns the icons.
        reads (ImageReads): The images read, by key.
        icons (dict[str | None, IndirectObject]): The icon built for each key.
        to_draw (dict[int, list[_ImagePlacement]]): The images to draw on
            each page, by page number.
    """

    writer: PdfWriter
    reads: ImageReads
    icons: dict[str | None, IndirectObject] = dataclass_field(default_factory=dict)
    to_draw: dict[int, list[_ImagePlacement]] = dataclass_field(default_factory=dict)

    def icon(self, key: str | None, middleware: Image) -> IndirectObject:
        """Builds the icon of the image supplied for a key, the first time it is needed.

        Args:
            key (str | None): The key of the field.
            middleware (Image): The widget, which has a value.

        Returns:
            IndirectObject: The icon, as `build_icon` builds it.

        Raises:
            InvalidInputError: If the image can't be read, as
                `signature_image_handler` describes.
        """
        if key not in self.icons:
            stream = self.reads.read(key, middleware)
            with translating(
                InvalidInputError, field_label(middleware.name, middleware)
            ):
                self.icons[key] = build_icon(self.writer, stream)
        return self.icons[key]


def signature_image_handler(
    widget: DictionaryObject,
    middleware: Signature | Image,
    images_to_draw: list[_ImagePlacement],
    stream: bytes,
) -> None:
    """Handles signature and image widgets by extracting image data and preparing it for drawing.

    This function processes signature and image widgets with `draw_on_page` found
    in a PDF form. It prepares the image, which the fill read once for the widget's key, for
    drawing on the form. The function calculates the position and dimensions of the image
    based on the widget's properties and the `preserve_aspect_ratio` setting. The image data
    is then stored in a list for later drawing. Filling calls it only for a widget with a
    value, so it always adds an image.

    Args:
        widget (DictionaryObject): The widget dictionary representing the signature or image field.
        middleware (Signature | Image): The middleware object containing the image data and
            properties.
        images_to_draw (list[_ImagePlacement]): A list to store image data for drawing.
        stream (bytes): The image, as `ImageReads.read` reads it.

    Raises:
        InvalidInputError: If the image can't be read, such as a path that
            doesn't exist, or data that isn't an image. It names the field,
            is also the `OSError` that reading it raised, such as
            `FileNotFoundError` or PIL's `UnidentifiedImageError`, and has
            that error as its cause. For a path that can't name a file, such
            as one with a null character, that error is a `ValueError`
            instead.
    """
    # the image is decoded even when its size isn't used, so data that isn't
    # an image fails here, naming the field, rather than when it is drawn
    with translating(InvalidInputError, field_label(middleware.name, middleware)):
        image_width, image_height = get_image_dimensions(stream)
    if not middleware.preserve_aspect_ratio:
        image_width, image_height = 0, 0
    x, y, width, height = get_draw_image_resolutions(
        widget, middleware.preserve_aspect_ratio, image_width, image_height
    )
    images_to_draw.append(
        {
            "stream": stream,
            "x": x,
            "y": y,
            "width": width,
            "height": height,
        }
    )


def show_image(
    widget: DictionaryObject,
    middleware: Image,
    key: str | None,
    images: FillImages,
) -> None:
    """Shows the image of an image field in one of its widgets.

    The widget stays, with the image as its icon and a normal appearance that
    shows it, as `show_icon` describes, stretched to the icon area or, with
    `preserve_aspect_ratio`, fitted in it. The widgets of a key share one
    icon. Filling calls it only for a widget with a value.

    Args:
        widget (DictionaryObject): The widget annotation, which the writer of
            `images` owns.
        middleware (Image): The middleware object containing the image data
            and the `preserve_aspect_ratio` setting.
        key (str | None): The key of the field.
        images (FillImages): The images of the fill.

    Raises:
        InvalidInputError: If the image can't be read, as
            `signature_image_handler` describes.
    """
    icon = images.icon(key, middleware)
    show_icon(images.writer, widget, icon, middleware.preserve_aspect_ratio)


def _is_filled_by(widget: WidgetType, annot: DictionaryObject) -> bool:
    """Checks whether filling a widget changes an annotation with its key.

    A key can name fields of different types, such as a checkbox and a radio
    group with the same short name. An annotation of another type than the
    widget, from `get_widget_type`, which doesn't depend on its appearance
    state, keeps its value, as do annotations that aren't a supported widget,
    such as a field with an unknown `/FT`, a pushbutton, or a button without
    an appearance state, so a key fills only the fields it gives access to,
    as `apply_widget_hooks` changes them. A radio group fills only radio
    options, so no other annotation takes an option index.

    Args:
        widget (WidgetType): The widget under the annotation's key.
        annot (DictionaryObject): The widget annotation.

    Returns:
        bool: True if filling the widget changes the annotation.
    """
    return get_widget_type(annot) is type(widget)


def update_widget(
    occurrence: WidgetOccurrence,
    widget: WidgetType,
    key: str | None,
    radio_options: dict[str | None, list[WidgetOccurrence]],
    images: FillImages,
    generate_appearance_streams: bool,
    readonly: bool,
    write_value: bool = True,
) -> bool:
    """Updates a single widget's value and handles its properties.

    This function updates the value of a single PDF form widget based on its type. It sets
    the read-only flag first when requested, skips value updates when the
    middleware value is ``None`` or filling the widget doesn't change the
    annotation, such as a checkbox with the short name of a radio group or a
    field that isn't a supported widget, collects the options of each radio
    group in order, which `fill` selects once every page is visited, shows
    the image of an image field in the widget, as `show_image` describes, and
    prepares the images of signature and image fields whose widget has
    `draw_on_page` for later drawing instead of writing image data directly
    into the annotation. A text field or dropdown it writes loses its
    appearance unless appearance streams are generated, as
    `remove_appearance` describes.

    Args:
        occurrence (WidgetOccurrence): The widget and the field it belongs to.
        widget (WidgetType): The widget middleware object containing the new value.
        key (str | None): The unique key identifying the widget.
        radio_options (dict[str | None, list[WidgetOccurrence]]): The options of
            each radio group so far, by key, in the order they are filled.
        images (FillImages): The images of the fill, which gets the images to
            draw on the occurrence's page.
        generate_appearance_streams (bool): If True, keeps the border and
            background of the appearance of a text field or dropdown it
            writes, for the generator to draw the value in.
        readonly (bool): Whether to make the widget read-only to prevent further editing.
        write_value (bool): False to leave the value unchanged, such as the
            value of a checkbox, text field, or dropdown that wasn't supplied
            and is still the one the PDF holds. Defaults to True.

    Returns:
        bool: True if an image or signature was prepared for drawing, False
            otherwise, such as for an image shown in its widget.
    """
    annot = occurrence.widget.obj
    if readonly:
        update_field_readonly(annot, True)
    if widget.value is None or not write_value or not _is_filled_by(widget, annot):
        return False

    any_image_to_draw = False
    # an image field is also a Signature, so it is checked first
    if isinstance(widget, Image) and not widget.draw_on_page:
        show_image(annot, widget, key, images)
    elif isinstance(widget, Signature):
        signature_image_handler(
            annot,
            widget,
            images.to_draw.setdefault(occurrence.page, []),
            images.reads.read(key, widget),
        )
        any_image_to_draw = True
    elif isinstance(widget, Radio):
        radio_options.setdefault(key, []).append(occurrence)
    elif isinstance(widget, Checkbox):
        update_checkbox_value(annot, widget.value)
    elif isinstance(widget, Dropdown):
        update_dropdown_value(annot, widget, generate_appearance_streams)
    elif isinstance(widget, Text):
        update_text_value(annot, widget, generate_appearance_streams)

    return any_image_to_draw


def handle_image_drawing(
    result: bytes,
    images_to_draw: dict[int, list[_ImagePlacement]],
) -> bytes:
    """Merges prepared images and signatures with the filled PDF.

    This function takes the filled PDF and a dictionary of images to draw (from signatures
    or image fields), combines that page-indexed structure into watermark drawing
    instructions, and merges those image watermarks into the PDF.

    Args:
        result (bytes): The filled PDF as bytes.
        images_to_draw (dict[int, list[_ImagePlacement]]): A dictionary mapping page numbers to
            lists of image data.

    Returns:
        bytes: The PDF with images and signatures merged.
    """
    images = []
    for page, elements in images_to_draw.items():
        images.extend(
            [{"page_number": page, "type": "image", **element} for element in elements]
        )

    return merge_watermarks_with_pdf(result, create_watermarks_and_draw(result, images))


def fill(
    template: bytes | PdfWriter,
    widgets: dict[str | None, WidgetType],
    generate_appearance_streams: bool,
    use_full_widget_name: bool,
    supplied: set[str | None],
    readonly: bool = False,
    reads: ImageReads | None = None,
    signing: Collection[str | None] = (),
) -> tuple[bytes, bytes | None]:
    """Fills a PDF template with the given widgets.

    This function fills a PDF template with the provided widget values. It iterates through the
    widgets on each page of the PDF and updates their values based on the provided `widgets`
    dictionary. The function supports text fields, checkboxes, radio buttons, dropdowns,
    images, and signatures. A field of another type than the widget under its key,
    such as a checkbox with the short name of a radio group, keeps its value, as
    does a field that isn't a supported widget, so an image or signature fill
    doesn't remove it, and a radio group fills only its own options. Once
    every page is visited, the option at a radio group's index is selected, and the
    other options of its key are cleared, with the other widgets of their fields, including those
    that a field's `/Kids` doesn't list. Radio fields that share a short name
    are one group, so the fields of the other options get the value /Off,
    but only when the group's value is supplied or isn't the one the PDF
    holds, `held_value`; otherwise only the selected option's field is
    written, so a fill that leaves the key keeps every field's selection.
    An option without an on state, as `get_on_state` describes, can't be
    selected. A checkbox without one is filled as `update_checkbox_value`
    describes. A checkbox, text field, or dropdown whose value wasn't
    supplied, and is still the one the PDF holds, isn't written again, as
    `is_unchanged` describes. A text field or dropdown that is written loses its
    appearance, unless appearance streams are generated. It can set fields read-only during
    filling. An image field keeps its widgets, each of which shows the image,
    and its page content stays as it is. A signature field without
    `draw_on_page` has no value, so it stays as it is, for `sign_field` to sign.
    When signature or image fields whose widget has `draw_on_page` have
    images, it removes only the widgets whose images
    were prepared, including their field-tree entries, and returns a second
    stream with the image watermarks applied. All other annotations retain
    their existing references.

    Args:
        template (bytes | PdfWriter): The template or a writer with styles applied.
        widgets (dict[str | None, WidgetType]): Widgets to fill, keyed by field name.
        generate_appearance_streams (bool): If True, keeps the borders and
            backgrounds of the appearances of the text fields and dropdowns it
            writes, for the generator to draw the values in.
        use_full_widget_name (bool): Whether to use the full widget name when looking up widgets
                                      in the `widgets` dictionary.
        supplied (set[str | None]): The keys whose values the caller supplied.
        readonly (bool): Whether to make form fields read-only. Defaults to False.
        reads (ImageReads | None): Where to keep the images it reads, so a
            caller can move their readers back if it fails. Defaults to None,
            for a new one.
        signing (Collection[str | None]): The keys of the signature fields that
            digital IDs sign once the PDF is filled, which `readonly` leaves
            alone, since a signature can't be added to a read-only field, and
            `sign_fields` makes each one read-only as it signs it. Defaults to
            none.

    Returns:
        tuple[bytes, bytes | None]: A tuple containing the filled PDF as bytes and the image-drawn
               stream as bytes when an image or signature was drawn. The second
               tuple item is None when no image drawing is needed.

    Raises:
        InvalidInputError: If an image or signature can't be read, as
            `signature_image_handler` describes.
        UnsupportedFeatureError: If the radio option to select has no on
            state. The error names the field and is also a `ValueError`.
    """
    out = field_writer(template) if isinstance(template, bytes) else template
    write_values = {
        key: key in supplied or not is_unchanged(widget)
        for key, widget in widgets.items()
    }

    radio_options: dict[str | None, list[WidgetOccurrence]] = {}
    images = FillImages(out, ImageReads() if reads is None else reads)
    graph = FieldGraph.discover(out)
    consumed = {}
    for occurrence in graph.widgets:
        node = occurrence.widget
        key = node.full_key if use_full_widget_name else node.short_key
        widget = widgets.get(key)
        if widget is None:
            continue
        if update_widget(
            occurrence,
            widget,
            key,
            radio_options,
            images,
            generate_appearance_streams,
            readonly and key not in signing,
            write_values[key],
        ):
            consumed[id(node.obj)] = node.obj

    _fill_radio_groups(radio_options, widgets, supplied)

    if consumed:
        _detach_consumed(out, graph, consumed)

    result = write_pdf(out)

    if not consumed:
        return result, None

    return result, handle_image_drawing(result, images.to_draw)


def _fill_radio_groups(
    radio_options: dict[str | None, list[WidgetOccurrence]],
    widgets: dict[str | None, WidgetType],
    supplied: set[str | None],
) -> None:
    """Apply each selection once all pages have contributed their options."""
    for key, options in radio_options.items():
        widget = widgets[key]
        index = cast("int", widget.value)
        if index < len(options):
            selected = options[index].widget.obj
            state = get_on_state(selected)
            if state is None:
                msg = (
                    f"{field_label(key, widget)}: Cannot select option "
                    f"{index}: its normal appearance (/N) has no on state."
                )
                raise UnsupportedFeatureValueError(msg)
            if key not in supplied and widget.value == widget.held_value:
                # the caller left the selection as the PDF holds it, so the
                # other fields with the key keep theirs
                field = options[index].field
                options = [each for each in options if each.field is field]
            update_radio_value(selected, state, [each.widget.obj for each in options])


def _detach_consumed(
    writer: PdfWriter, graph: FieldGraph, consumed: dict[int, DictionaryObject]
) -> None:
    """Detach images after all lookups, retaining names needed by surviving children."""
    for page in writer.pages:
        annotations = get_array(page, Annots)
        annotations[:] = [
            ref for ref in annotations if id(ref.get_object()) not in consumed
        ]

    children = _find_surviving_children(graph, consumed)
    replacements = {key: _replacement_parent(writer, graph, key) for key in children}
    for widget in consumed.values():
        detach_field(writer, widget)

    for key, kids in children.items():
        replacement = replacements[key]
        # Preserve /Kids order and include children linked only by /Parent.
        for child_key in dict.fromkeys((*graph.nodes[key].children, *kids)):
            if child_key in kids:
                obj = replacements.get(child_key, kids[child_key])
                ref = add_object(writer, obj)
                get_array(replacement, Kids).append(ref)
                obj[NameObject(Parent)] = replacement.indirect_reference


def _find_surviving_children(
    graph: FieldGraph, consumed: dict[int, DictionaryObject]
) -> dict[int, dict[int, DictionaryObject]]:
    """Find every consumed ancestor needed by a surviving field.

    Work from the original links so adjacent consumed widgets can share a
    branch.

    Args:
        graph (FieldGraph): The fields, before any is detached.
        consumed (dict[int, DictionaryObject]): The detached images by `id`.

    Returns:
        dict[int, dict[int, DictionaryObject]]: The children to keep of each
            consumed ancestor, by the `id` of each, in the order found.
    """
    children: dict[int, dict[int, DictionaryObject]] = {}
    for key, node in graph.nodes.items():
        if key in consumed or node.parent not in consumed:
            continue
        for child, ancestor in pairwise(graph.lineage(node)):
            parent = id(ancestor.obj)
            if parent not in consumed:
                break
            children.setdefault(parent, {})[id(child.obj)] = child.obj
    return children


def _replacement_parent(
    writer: PdfWriter, graph: FieldGraph, key: int
) -> DictionaryObject:
    """Keep a consumed field's place in the tree without its widget data."""
    node = graph.nodes[key]
    parent = DictionaryObject({NameObject(Kids): ArrayObject()})
    if T in node.obj:
        parent[NameObject(T)] = node.obj.raw_get(T)
    reference = add_object(writer, parent)

    # Replace the original before detaching it, so an only child doesn't
    # leave an empty ancestor. A cycle must end at the replacement instead.
    if node.parent is None:
        siblings = (
            get_array(graph.acroform, Fields) if graph.acroform is not None else []
        )
    elif graph.last_in_lineage(node).parent != key:
        parent[NameObject(Parent)] = node.obj.raw_get(Parent)
        siblings = get_array(graph.nodes[node.parent].obj, Kids)
    else:
        return parent

    for index, sibling in enumerate(siblings):
        if sibling.get_object() is node.obj:
            siblings[index] = reference
    return parent
