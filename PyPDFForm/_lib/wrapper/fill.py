"""Fill the form of a `PdfWrapper`, as the Fill PDF forms page describes."""

from __future__ import annotations

from collections.abc import Mapping
from os import PathLike
from typing import Self, TypedDict, Unpack

from ..core.deprecation import reject_unsupported_kwargs
from ..core.errors import InvalidInputTypeError
from ..core.inputs import Readable
from ..core.rules.properties import Boolean
from ..model.widgets.dropdown import Dropdown
from ..model.widgets.image import Image
from ..operations.fill import ImageReads, fill
from ..pdf.fields.values import record_pdf_value
from .core import WrapperCore

_FillValue = str | bool | int | float | PathLike | Readable[bytes] | bytes | None


class _FillArguments(TypedDict, total=False):
    """Optional settings accepted when filling a form."""

    readonly: bool


class FillMethods(WrapperCore):
    """The method that fills a form."""

    def fill(
        self,
        data: Mapping[str, _FillValue] | Mapping[str | None, _FillValue],
        **kwargs: Unpack[_FillArguments],
    ) -> Self:
        """
        Fills the PDF form with data from a dictionary.

        Only keys that already exist in `self.widgets` are applied, and a value of
        None leaves its field as it is, as if its key weren't given. A field that
        shares a key with a widget of another type, such as a checkbox and a radio
        group with the same short name, keeps its value, and so does a field that
        `self.widgets` doesn't have because its type isn't supported; their widgets
        are still made read-only with `readonly=True`. A radio group fills only its
        own options.
        A checkbox, text field, or dropdown whose value isn't supplied, and is
        still the one the PDF holds, as read or last filled, isn't written
        again, so it keeps its appearance. A text field or dropdown that is
        written loses its appearance, so PDF viewers draw the new value, and so
        does a checkbox whose normal appearance has no on state. When
        `read()` generates appearance streams, which needs both
        `need_appearances` and `generate_appearance_streams`, it keeps the
        border and background of its appearance instead, which the generator
        draws the new value in.
        An image field keeps its widgets, which show the image, stretched to
        the field or, with `preserve_aspect_ratio`, fitted in it, and the page
        content stays as it is. The image is then the field's, so its widget's
        `value` and `stream`, and its entry in `data`, are None, and the next
        fill shows it only if it is supplied again. With the field's
        `draw_on_page` setting, the image is drawn on the page and the field
        removed instead, as for a signature. Filling delegates to the
        lower-level filler, which draws signatures and those images onto the
        page and removes only the consumed widgets. Other annotations and
        unfilled signature/image fields are preserved. After image drawing, the
        widget cache is refreshed to remove consumed fields while retaining the
        middleware objects for surviving fields so subsequent style updates can
        still use them. With `readonly=True`, every remaining widget reports
        `readonly` as True.
        Supplied and retained values are prepared before any assignments or PDF
        hooks are applied, so an invalid choice index or ambiguous dropdown string
        leaves widget values, pending hooks, and PDF state unchanged. Only supplied
        values are assigned. If later processing raises, such as for an invalid
        image, widget values and the PDF are restored before the error propagates.
        Each image or signature file object that was read is then moved back to
        where it was, so the fill can be tried again. A widget whose value is one
        that can't be moved back, such as a pipe, gets the bytes that were read
        from it instead, in a new file object.

        Args:
            data (Mapping[str, _FillValue] | Mapping[str | None, _FillValue]): A dictionary
                where keys are form field names and values are the data to fill the fields with:
                a string, integer, or float for a text field, True or False for a checkbox, an
                option index for a radio group, an option index or a string for a dropdown, and
                a path, bytes, or a file-like object for an image or signature. None leaves a
                field as it is.
            **kwargs: Additional keyword arguments:
                - `readonly` (bool): Whether to make form fields read-only when filling
                  (default: False). False does not make existing read-only fields editable.

        Returns:
            PdfWrapper: The `PdfWrapper` object, allowing for method chaining.

        Raises:
            InvalidInputError: If `data` isn't a mapping, a keyword argument other than
                `readonly` is passed, `readonly` isn't True or False, or a value is of the wrong
                type for its field, as the field's `value_rule` describes, such as `"yes"` for a
                checkbox, which is also a `TypeError`; or a text value is longer than its
                field's maximum length, an integer dropdown or radio index is out of range, or a
                dropdown string matches options that differ, which is also a `ValueError`.
                Nothing is changed. If an image or signature can't be read, such as a path that
                doesn't exist or data that isn't an image, the error is also the `OSError` that
                reading it raised, which is its cause, and names the field. The widget values
                and the PDF are restored.
            UnsupportedFeatureError: If `readonly` is True and the parent fields of a field form
                a cycle, or the radio option to select has no on state in its normal appearance
                (`/N`). The error names the field and is also a `ValueError`. Nothing is
                changed.
            InvalidOperationError: If the PDF is signed, whatever the arguments.
                Nothing is changed. It is also a `ValueError`.
        """

        self._check_unsigned("Cannot fill fields")
        reject_unsupported_kwargs(self, "fill", kwargs, ["readonly"])
        if not isinstance(data, Mapping):
            msg = (
                "fill argument 'data' must be a dictionary or other mapping, "
                f"not {type(data).__name__}."
            )
            raise InvalidInputTypeError(msg)
        readonly = Boolean().check(
            kwargs.get("readonly", False), "fill argument 'readonly'"
        )
        # None leaves a field as it is, so it is neither staged nor written
        data = {key: value for key, value in data.items() if value is not None}
        pending = [
            self.widgets[key].prepare_fill(value)
            for key, value in data.items()
            if key in self.widgets
        ]
        for key, widget in self.widgets.items():
            if key not in data:
                widget.validate_current_value()

        # A dropdown string can queue new choices when the prepared value
        # is applied. Those hooks need their own read before filling.
        batch_styles = not any(
            isinstance(value, str) and isinstance(self.widgets.get(key), Dropdown)
            for key, value in data.items()
        )
        reads = ImageReads()
        try:
            with self._restore_on_failure(defer=True, for_fill=batch_styles) as (
                cleared,
                writer,
            ):
                for apply in pending:
                    apply()

                # the widget's own field lost its selection, so a value the
                # widget has was assigned since and is written
                replaced = {each.key for each in cleared if each.read}
                filled_stream, image_drawn_stream = fill(
                    self._read() if writer is None else writer,
                    self.widgets,
                    generate_appearance_streams=self._generates_appearances,
                    use_full_widget_name=self.use_full_widget_name,
                    supplied=set(data) | replaced,
                    readonly=readonly,
                    reads=reads,
                )

                self._stream = (
                    image_drawn_stream
                    if image_drawn_stream is not None
                    else filled_stream
                )
                for widget in self.widgets.values():
                    if isinstance(widget, Image) and not widget.draw_on_page:
                        # the field shows the image now, and a pushbutton holds no
                        # value, so the image isn't shown again by the next fill
                        widget.__dict__["_value"] = None
                    if widget.value is not None:
                        # the PDF now holds it, so the next fill doesn't write it again
                        record_pdf_value(widget)
                        widget.held_value = widget.__dict__["_value"]
                if image_drawn_stream is not None:
                    self._init_helper()
        except Exception:
            # the widgets are restored, so the readers of the images that
            # were read are moved back for the next fill
            reads.rewind(self.widgets)
            raise

        if readonly:
            for widget in self.widgets.values():
                # the PDF already has the flag, so no hook is queued
                widget.__dict__["readonly"] = True

        return self
