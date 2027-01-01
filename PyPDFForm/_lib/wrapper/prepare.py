"""Create form fields on a `PdfWrapper`, as the Create form fields page describes."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict
from typing import TYPE_CHECKING, Any, Self

from ..core.errors import InvalidInputValueError, field_label, quote_key
from ..core.rules.arguments import check_placements
from ..model.fields import (
    CheckBoxField,
    DropdownField,
    FieldTypes,
    ImageField,
    RadioGroup,
    SignatureField,
)
from ..model.widgets.dropdown import Dropdown
from ..model.widgets.text import Text
from ..operations.draw import copy_watermark_widgets
from ..operations.font import get_font_resource_names
from ..operations.inspect import get_key_types
from ..operations.prepare.lookup import get_builder
from .core import WrapperCore

if TYPE_CHECKING:
    from collections.abc import Sequence


class PrepareMethods(WrapperCore):
    """The methods that create form fields."""

    def bulk_create_fields(self, fields: Sequence[FieldTypes]) -> Self:
        """
        Creates multiple new form fields (widgets) on the PDF in a single operation.

        This method takes a list of field definition objects (`FieldTypes`),
        groups them by creation strategy, and then delegates each group to the
        internal `_bulk_create_fields` method. Signatures and images are processed
        separately because each constructs a different PDF annotation; checkboxes
        and radio groups are grouped together because they share ReportLab button
        handling; multiple dropdown fields are routed through the general creation
        path. Every argument of every field, including its page, is checked
        before any field is created. A field's name must not be empty or the
        key of a field of another type, including a field created before it,
        since a key gives access only to the field that comes last; fields of
        one type can share a key. Changes that apply to created fields, such
        as their fonts, are then applied, so a font that isn't available fails
        here rather than in `read()`. If creating any group or applying these
        changes raises, the PDF and widgets are restored, so no field is
        created.

        Args:
            fields (Sequence[FieldTypes]): A list of field definition objects
                (e.g., `TextField`, `CheckBoxField`, etc.) to be created.

        Returns:
            PdfWrapper: The `PdfWrapper` object, allowing for method chaining.

        Raises:
            InvalidInputError: If an item isn't a field, an argument is of the
                wrong type or out of range, a name is empty or the key of a
                field of another type, a page isn't a page of the PDF, a
                radio group's `x` and `y` have different lengths, or a font
                isn't a registered font, a font of the PDF, or the resource name
                of a font of the PDF. The error names the field and is also a
                `TypeError` for a value of the wrong type and a `ValueError`
                otherwise.
            InvalidOperationError: If the PDF is signed, whatever the arguments.
                Nothing is changed. It is also a `ValueError`.
        """

        self._check_unsigned("Cannot create fields")
        fields = check_placements(
            fields,
            FieldTypes,
            "bulk_create_fields argument 'fields'",
            "a field, such as Fields.TextField",
            self._page_count,
        )
        self._check_created_names(fields)

        needs_separate_creation = [
            CheckBoxField,
            RadioGroup,
            DropdownField,
            SignatureField,
            ImageField,
        ]
        needs_separate_creation_dict = defaultdict(list)
        general_creation = []

        for each in fields:
            if type(each) in needs_separate_creation:
                needs_separate_creation_dict[type(each)].append(each)
            else:
                general_creation.append(each)

        needs_separate_creation_dict[CheckBoxField] = needs_separate_creation_dict.pop(
            CheckBoxField, []
        ) + needs_separate_creation_dict.pop(RadioGroup, [])

        if (
            DropdownField in needs_separate_creation_dict
            and len(needs_separate_creation_dict[DropdownField]) > 1
        ):
            general_creation += needs_separate_creation_dict.pop(DropdownField, [])

        with self._restore_on_failure():
            for each in list(needs_separate_creation_dict.values()) + [
                general_creation
            ]:
                if each:
                    self._bulk_create_fields(each)
            # applies the queued changes of the created fields, such as fonts
            self._read()

        return self

    def _check_created_names(self, fields: list) -> None:
        """
        Checks that each field to create shares its key only with fields of its type.

        A created field has no parent, so its key is its name, with or without
        full names. A key gives access only to the field that comes last in the
        PDF, so the fields of another type with that key couldn't be filled or
        changed by it. Fields of one type that share a key are filled and
        changed together, so they are allowed. Each field is compared with the
        fields of the PDF and the fields before it in `fields`.

        Args:
            fields (list): The checked fields to create.

        Raises:
            InvalidInputError: If a field's name is the key of a field of
                another type. It is also a `ValueError`.
        """
        types = None
        for i, field in enumerate(fields):
            if types is None:
                # a field to create is on a page, so the PDF isn't empty
                types = get_key_types(self._stream, self.use_full_widget_name)
            kinds = types.setdefault(field.name, {})
            other = next((each for each in kinds if each is not field.MIDDLEWARE), None)
            if other is not None:
                msg = (
                    f"{field.describe(i)} argument 'name' must not be the key of a "
                    f"field of another type, such as {other.__name__} field "
                    f"{quote_key(field.name)}."
                )
                raise InvalidInputValueError(msg)
            kinds[field.MIDDLEWARE] = None

    def _check_font_resources(self, widgets: list) -> None:
        """
        Checks that each font resource name given to a created field exists.

        A font is looked up as `_font_resource` describes, as the font change
        does, so a registered font is found by its name, even one starting
        with a slash. A font starting with a slash that isn't found is used as
        the resource name in the field's default appearance, so it must be a
        font resource of the PDF's AcroForm, or the font the created field
        already uses, which its own appearance provides. Other fonts that
        aren't found are rejected when the font change is applied. This runs
        after the fields are created and before their changes are queued.

        Args:
            widgets (list): The creation widgets of the created fields.

        Raises:
            InvalidInputError: If such a font is neither. It is also a
                `ValueError`.
        """

        resources = None
        for widget in widgets:
            for name, font in widget.hook_params:
                if not self._is_unresolved_font(widget, name, font):
                    continue
                if resources is None:
                    resources = get_font_resource_names(self._stream)
                if font not in resources:
                    created = self.widgets[widget.name]
                    msg = (
                        f"{field_label(widget.name, created)} argument 'font' must "
                        "be a registered font, a font of the PDF, or the resource "
                        f"name of a font of the PDF, not {font!r}."
                    )
                    raise InvalidInputValueError(msg)

    def _is_unresolved_font(self, widget: Any, name: str, font: Any) -> bool:
        """
        Checks whether a created field's font must be a font resource of the PDF.

        Args:
            widget (Any): The creation widget of the created field.
            name (str): The name of one of its hook parameters.
            font (Any): The parameter's value.

        Returns:
            bool: True for a font starting with a slash that the created field
                doesn't already use, and that isn't found as `_font_resource`
                describes.
        """
        if name != "font" or not font.startswith("/"):
            return False
        created = self.widgets[widget.name]
        return not (
            (isinstance(created, (Text, Dropdown)) and font == created.font)
            or self._font_resource(font) is not None
        )

    def _bulk_create_fields(self, fields: Sequence[FieldTypes]) -> Self:
        """
        Internal method to create multiple new form fields (widgets) on the PDF in a single
        operation.

        This method takes a list of field definition objects (`FieldTypes`),
        converts them into widget objects, creates page-aligned watermark PDFs for
        those widgets, copies the generated widget annotations into the current PDF,
        refreshes the widget cache, and applies any hook parameters captured during
        field construction.

        Args:
            fields (Sequence[FieldTypes]): A list of field definition objects
                (e.g., `TextField`, `CheckBoxField`, etc.) to be created.

        Returns:
            PdfWrapper: The `PdfWrapper` object, allowing for method chaining.
        """

        widgets = []
        for field in fields:
            field_dict = asdict(field)
            widget_class = get_builder(type(field), field_dict["_widget_class"])
            name = field_dict.pop("name")
            page_number = field_dict.pop("page_number")
            x = field_dict.pop("x")
            y = field_dict.pop("y")
            widgets.append(
                widget_class(
                    name=name,
                    page_number=page_number,
                    x=x,
                    y=y,
                    **{k: v for k, v in field_dict.items() if v is not None},
                )
            )

        watermarks = widgets[-1].bulk_watermarks(widgets, self._read())
        # Case: List of watermark PDFs, each corresponding to an output page.
        self._stream = copy_watermark_widgets(
            self._read(),
            watermarks,
            [widget.name for widget in widgets],
        )

        self._init_helper()
        self._check_font_resources(widgets)

        for widget in widgets:
            for k, v in widget.hook_params:
                setattr(self.widgets[widget.name], k, v)

        return self
