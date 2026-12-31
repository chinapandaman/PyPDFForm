"""Fill the form of a `PdfWrapper`, as the Fill PDF forms page describes."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import nullcontext
from os import PathLike
from typing import TYPE_CHECKING, Self, TypedDict, Unpack

from ..core.deprecation import reject_unsupported_kwargs
from ..core.errors import (
    GENERATE_APPEARANCES,
    AppearancesNeededError,
    InvalidInputTypeError,
    InvalidInputValueError,
    InvalidOperationNotImplementedError,
    UnsupportedFeatureValueError,
    field_label,
)
from ..core.inputs import Readable
from ..core.rules.properties import Boolean
from ..model.digital_signature import DigitalSignature
from ..model.widgets.dropdown import Dropdown
from ..model.widgets.image import Image
from ..model.widgets.signature import Signature
from ..operations.fill import ImageReads, fill
from ..operations.sign import sign_field
from ..operations.sign_checks import check_signable
from ..operations.style.hooks import check_cleared_selections
from ..pdf.fields.values import record_pdf_value
from ..pdf.form_fonts import load_form
from ..pdf.versions import get_version
from .core import WrapperCore

if TYPE_CHECKING:
    from ..model.widgets import WidgetType

_FillValue = (
    str
    | bool
    | int
    | float
    | PathLike
    | Readable[bytes]
    | bytes
    | DigitalSignature
    | None
)

# what an AppearancesNeededError adds when the generator drew the appearances
_NOT_GENERATED = "PyPDFForm can't generate the appearance streams they need."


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
        removed instead, as for a signature field with `draw_on_page`. Filling
        delegates to the lower-level filler, which draws those images onto the
        page and removes only the consumed widgets. Other annotations and
        unfilled signature/image fields are preserved. After image drawing, the
        widget cache is refreshed to remove consumed fields while retaining the
        middleware objects for surviving fields so subsequent style updates can
        still use them. With `readonly=True`, every remaining widget reports
        `readonly` as True.
        A signature field without `draw_on_page` is signed with a digital ID:
        a `DigitalSignature`, or a PKCS#12 file as a path, bytes or a binary
        file object, for an ID without a password. Only one field can be signed,
        and a `DigitalSignature` only for such a field. Everything else the
        call changes is applied first, and the PDF is prepared as `read()`
        prepares it, with the wrapper's appearance settings, then signed, as
        `sign_field` describes: the field keeps its widget, which shows who
        signed it and when, and `readonly=True` makes it read-only too. The
        PDF is then signed, so `read()` and `write()` give the signed bytes and
        every later change is rejected. The signature field's `value`,
        `stream` and entry in `data` stay None. A form that asks viewers to
        draw its fields, or a text field or dropdown with a value but no
        appearance stream, can't be signed, since viewers would draw what the
        signature doesn't cover, so `generate_appearance_streams=True` may be
        needed even to only sign. The field, the PDF and the request are checked
        before anything changes, as `check_signable` describes, and the
        appearances once the PDF is prepared. The digital ID is read once.
        Supplied and retained values are prepared before any assignments or PDF
        hooks are applied, so an invalid choice index or ambiguous dropdown string
        leaves widget values, pending hooks, and PDF state unchanged. Only supplied
        values are assigned. If later processing raises, such as for an invalid
        image, or is interrupted, such as by Ctrl+C, widget values and the PDF are
        restored before the exception propagates.
        Each image or signature file object that was read is then moved back to
        where it was, so the fill can be tried again. A widget whose value is one
        that can't be moved back, such as a pipe, gets the bytes that were read
        from it instead, in a new file object. A digital ID read from one can't
        be read again, so the fill needs the ID again, as `DigitalSignature`
        describes.

        Args:
            data (Mapping[str, _FillValue] | Mapping[str | None, _FillValue]): A dictionary
                where keys are form field names and values are the data to fill the fields with:
                a string, integer, or float for a text field, True or False for a checkbox, an
                option index for a radio group, an option index or a string for a dropdown, a
                path, bytes, or a file-like object for an image field or for a signature field
                with `draw_on_page`, and a `DigitalSignature`, or the PKCS#12 data of an ID
                without a password as a path, bytes or file-like object, for a signature field
                without it. None leaves a field as it is.
            **kwargs: Additional keyword arguments:
                - `readonly` (bool): Whether to make form fields read-only when filling
                  (default: False). False does not make existing read-only fields editable.

        Returns:
            PdfWrapper: The `PdfWrapper` object, allowing for method chaining.

        Raises:
            InvalidInputError: If `data` isn't a mapping, a keyword argument other than
                `readonly` is passed, `readonly` isn't True or False, or a value is of the wrong
                type for its field, as the field's `value_rule` describes, such as `"yes"` for a
                checkbox, or a `DigitalSignature` for any field but a signature field without
                `draw_on_page`, which is also a `TypeError`; or a text value is longer than its
                field's maximum length, an integer dropdown or radio index is out of range, a
                dropdown string matches options that differ, or a `DigitalSignature` is given
                for a key that no field has, which is also a `ValueError`.
                Nothing is changed. If an image or signature can't be read, such as a path that
                doesn't exist or data that isn't an image, the error is also the `OSError` that
                reading it raised, which is its cause, and names the field. For a path that can't
                name a file, such as one with a null character, that error is a `ValueError`
                instead. The widget values and the PDF are restored. A digital ID that can't be
                read, loaded or sign raises as `DigitalSignature.load` describes, and restores
                them too.
            UnsupportedFeatureError: If `readonly` is True and the parent fields of a field form
                a cycle, or the radio option to select has no on state in its normal appearance
                (`/N`). The error names the field and is also a `ValueError`. Nothing is
                changed. Also if the field to sign or the PDF can't be signed, as `sign_field`
                describes, such as an encrypted PDF or a hidden field.
            InvalidOperationError: If the PDF is signed, whatever the arguments.
                Nothing is changed. It is also a `ValueError`. Also if more than one field is to
                be signed, which is also a `NotImplementedError`, or the field to sign can't be,
                as `sign_field` describes, such as a read-only field or a form whose fields PDF
                viewers would draw, which says how to generate the appearance streams. The
                widget values and the PDF are restored.
            OutputError: If signing fails, as `sign_field` describes. The widget values and
                the PDF are restored.
        """

        self._check_unsigned("Cannot fill fields")
        reject_unsupported_kwargs(self, "fill", kwargs, ["readonly"])
        _check_mapping(data)
        readonly = Boolean().check(
            kwargs.get("readonly", False), "fill argument 'readonly'"
        )
        data, pending, signing = self._prepare_fill(data)

        # A dropdown string can queue new choices when the prepared value
        # is applied. Those hooks need their own read before filling.
        batch_styles = not any(
            isinstance(value, str) and isinstance(self.widgets.get(key), Dropdown)
            for key, value in data.items()
        )
        reads = ImageReads()
        with nullcontext() if signing is None else signing[1].rewinding():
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
                        signing=None if signing is None else signing[0],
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
                    if signing is not None:
                        # the checks that follow the block, before signing
                        check_cleared_selections(self._stream, cleared)
                        self._sign(*signing, readonly=readonly)
            except BaseException:
                # the widgets are restored, so the readers of the images that
                # were read are moved back for the next fill, also when the
                # fill is interrupted, such as by Ctrl+C
                reads.rewind(self.widgets)
                raise

        if readonly:
            for widget in self.widgets.values():
                # the PDF already has the flag, so no hook is queued
                widget.__dict__["readonly"] = True

        return self

    def _prepare_fill(
        self, data: Mapping[str, _FillValue] | Mapping[str | None, _FillValue]
    ) -> tuple[
        Mapping[str | None, _FillValue],
        list[Callable[[], None]],
        tuple[str, DigitalSignature] | None,
    ]:
        """
        Checks and prepares the values of a fill before anything changes.

        Args:
            data (Mapping[str, _FillValue] | Mapping[str | None, _FillValue]):
                The values to fill, a mapping.

        Returns:
            tuple[Mapping[str | None, _FillValue], list[Callable[[], None]],
                tuple[str, DigitalSignature] | None]: The values to assign,
                without None or digital IDs, the functions that assign them,
                as `Widget.prepare_fill` gives them, and the field to sign and
                its digital ID, as `_check_signing` gives them.

        Raises:
            InvalidInputError: If a value isn't allowed, as `fill` describes.
            InvalidOperationError: If the fill can't sign, as `_check_signing`
                describes.
            UnsupportedFeatureError: If the fill can't sign, as
                `_check_signing` describes.
        """
        digital_ids = _get_digital_ids(self.widgets, data)
        # None leaves a field as it is, so it is neither staged nor written,
        # and a digital ID is never a widget's value
        values = {
            key: value
            for key, value in data.items()
            if value is not None and key not in digital_ids
        }
        pending = [
            self.widgets[key].prepare_fill(value)
            for key, value in values.items()
            if key in self.widgets
        ]
        for key, widget in self.widgets.items():
            if key not in values:
                widget.validate_current_value()
        return values, pending, self._check_signing(digital_ids)

    def _check_signing(
        self, digital_ids: dict[str, DigitalSignature]
    ) -> tuple[str, DigitalSignature] | None:
        """
        Checks that a fill can sign the field it has a digital ID for.

        The PDF must not be encrypted, and the field must be one that
        `check_signable` accepts in the stored PDF, before anything changes.
        Filling and output then change only its appearances, which `sign_field`
        checks once the PDF is prepared.

        Args:
            digital_ids (dict[str, DigitalSignature]): The digital ID for each
                signature field to sign, as `_get_digital_ids` gives them.

        Returns:
            tuple[str, DigitalSignature] | None: The key of the field to sign
                and its digital ID, or None when no field is to be signed.

        Raises:
            InvalidInputError: If the field can't be signed, as `check_signable`
                describes.
            InvalidOperationError: If more than one field is to be signed,
                which is also a `NotImplementedError`, or the field can't be
                signed, as `check_signable` describes.
            UnsupportedFeatureError: If the field has no name and is given by
                its short name, the PDF is encrypted, or the field can't be
                signed, as `check_signable` describes. It is also a
                `ValueError`.
        """
        if not digital_ids:
            return None
        if len(digital_ids) > 1:
            names = ", ".join(f"'{key}'" for key in digital_ids)
            msg = (
                f"Cannot sign signature fields {names} in one fill: PyPDFForm "
                "signs only one signature field of a PDF."
            )
            raise InvalidOperationNotImplementedError(msg)
        key, signature = next(iter(digital_ids.items()))
        if key is None:
            msg = (
                "Cannot sign a signature field without a name by its short name. "
                "Open the PDF with use_full_widget_name=True to sign it by its full "
                "name."
            )
            raise UnsupportedFeatureValueError(msg)
        subject = f"Cannot sign signature field '{key}'"
        if self._encryption is not None:
            msg = f"{subject}: the PDF is encrypted."
            raise UnsupportedFeatureValueError(msg)
        check_signable(self._stream, key, self.use_full_widget_name)
        return key, signature

    def _sign(self, key: str, signature: DigitalSignature, readonly: bool) -> None:
        """
        Signs a field of the filled PDF and keeps the signed bytes.

        The PDF is prepared as `read()` prepares it, then signed, as
        `sign_field` describes. The wrapper then holds the signed PDF, as a
        wrapper opened from it does, and keeps its widgets.

        Args:
            key (str): The key of the signature field.
            signature (DigitalSignature): The digital ID and its password.
            readonly (bool): Whether the fill makes the fields read-only.

        Raises:
            InvalidInputError: If the digital ID can't be read, loaded or sign,
                as `sign_field` describes.
            InvalidOperationError: If the field can't be signed, as
                `sign_field` describes. When PDF viewers would draw fields, the
                error says how to generate the appearance streams they need,
                or that PyPDFForm can't. It is also a `ValueError`.
            UnsupportedFeatureError: If the PDF or the field can't be signed,
                as `sign_field` describes.
            OutputError: If signing fails, as `sign_field` describes.
        """
        prepared = self._output()
        try:
            signed = sign_field(
                prepared, key, signature, self.use_full_widget_name, readonly=readonly
            )
        except AppearancesNeededError as error:
            advice = (
                _NOT_GENERATED if self._generates_appearances else GENERATE_APPEARANCES
            )
            error.args = (f"{error} {advice}", *error.args[1:])
            raise

        self._stream = load_form(signed).stream
        self._signed_pdf = signed
        self._version = get_version(signed)
        self._init_helper()


def check_fill(
    pdf: FillMethods,
    data: Mapping[str, _FillValue] | Mapping[str | None, _FillValue],
) -> None:
    """
    Checks a fill as `PdfWrapper.fill` does before it changes anything.

    The CLI checks its fill before it asks for the passwords of digital IDs,
    so it gives the paths of the IDs, which aren't read.

    Args:
        pdf (FillMethods): The wrapper.
        data (Mapping[str, _FillValue] | Mapping[str | None, _FillValue]): The
            values to fill.

    Raises:
        InvalidInputError: If a value isn't allowed, as `PdfWrapper.fill`
            describes.
        InvalidOperationError: If the PDF is signed, or the fill can't sign,
            as `PdfWrapper.fill` describes.
        UnsupportedFeatureError: If the fill can't sign, as `PdfWrapper.fill`
            describes.
    """
    pdf._check_unsigned("Cannot fill fields")  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001 # pylint: disable=W0212
    _check_mapping(data)
    pdf._prepare_fill(data)  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001 # pylint: disable=W0212


def _check_mapping(data: object) -> None:
    """
    Checks that the data of a fill is a mapping.

    Args:
        data (object): The data.

    Raises:
        InvalidInputError: If it isn't a mapping. It is also a `TypeError`.
    """
    if not isinstance(data, Mapping):
        msg = (
            "fill argument 'data' must be a dictionary or other mapping, "
            f"not {type(data).__name__}."
        )
        raise InvalidInputTypeError(msg)


def _get_digital_ids(
    widgets: Mapping[str | None, WidgetType],
    data: Mapping[str, _FillValue] | Mapping[str | None, _FillValue],
) -> dict[str, DigitalSignature]:
    """
    Finds the digital IDs that a fill signs fields with.

    A signature field without `draw_on_page` takes a `DigitalSignature`, or
    PKCS#12 data as a path, bytes or file object, for an ID without a
    password, which is held in a new `DigitalSignature`. A `DigitalSignature`
    is checked for every key, even one that no field has.

    Args:
        widgets (Mapping[str | None, WidgetType]): The wrapper's widgets.
        data (Mapping[str, _FillValue] | Mapping[str | None, _FillValue]): The
            values to fill.

    Returns:
        dict[str, DigitalSignature]: The digital ID for each signature field
            to sign, in the order of `data`.

    Raises:
        InvalidInputError: If a `DigitalSignature` is given for a key that no
            field has, which is also a `ValueError`, or for another field than
            a signature field without `draw_on_page`, or such a field's value
            isn't bytes, a path or a readable object, which is also a
            `TypeError`. The error names the field.
    """
    result = {}
    for key, value in data.items():
        widget = widgets.get(key)
        if isinstance(value, DigitalSignature):
            if widget is None:
                msg = (
                    f"Cannot sign signature field '{key}': the PDF has no field "
                    "with this key."
                )
                raise InvalidInputValueError(msg)
            if not (isinstance(widget, Signature) and widget.signs_digitally):
                raise InvalidInputTypeError(_get_not_digital_message(key, widget))
            result[key] = value
        elif (
            value is not None
            and isinstance(widget, Signature)
            and widget.signs_digitally
        ):
            result[key] = DigitalSignature(widget.check_value(value))
    return result


def _get_not_digital_message(key: str | None, widget: WidgetType) -> str:
    """
    Says why a field can't be signed with a `DigitalSignature`.

    Args:
        key (str | None): The key of the field.
        widget (WidgetType): Its widget, which isn't a signature field without
            `draw_on_page`.

    Returns:
        str: The message.
    """
    label = field_label(key, widget)
    if isinstance(widget, Signature) and widget.signs_digitally is False:
        return (
            f"{label} draws an image, since its `draw_on_page` is True, so its "
            "value can't be a DigitalSignature. To sign it, disable `draw_on_page`."
        )
    return (
        f"{label} value can't be a DigitalSignature, since only signature "
        "fields sign with a digital ID."
    )
