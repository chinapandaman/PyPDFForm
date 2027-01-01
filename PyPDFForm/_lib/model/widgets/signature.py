"""
Module representing a signature widget.

This module defines the Signature class, which is a subclass of the
Widget class. It represents a signature form field in a PDF document, which
filling signs with a digital ID or, with `draw_on_page`, draws a handwritten
signature image on.
"""

from os import PathLike
from os.path import expanduser
from typing import Any

from ...core.errors import (
    ENABLE_DRAW_ON_PAGE,
    InvalidOperationValueError,
    field_label,
)
from ...core.inputs import Readable, read_bytes
from ...core.rules.properties import Boolean
from ...core.rules.values import ImageValue, ValueRule
from .base import Widget


class Signature(Widget[bytes | str | PathLike | Readable[bytes]]):
    """
    Represents a signature widget.

    By default, filling the field signs the PDF with a digital ID, which only
    `PdfWrapper.fill` takes, so the widget's `value` stays None. With the
    `draw_on_page` setting, filling draws a handwritten signature image on the
    page and removes the field instead. The widget's value is then that image,
    which it adapts into an image byte stream when the PDF is filled, and the
    image keeps its aspect ratio unless `preserve_aspect_ratio` is False, which
    only drawing uses. Both settings exist only on the widget, are kept when the
    widget is rebuilt, such as after renaming, and take True or False.
    """

    TYPE_SPECIFIC_PROPERTIES = frozenset({"draw_on_page"})
    LOCAL_SETTINGS = frozenset({"preserve_aspect_ratio", "draw_on_page"})
    SETTING_RULES = {"preserve_aspect_ratio": Boolean(), "draw_on_page": Boolean()}
    preserve_aspect_ratio: bool = True
    draw_on_page: bool = False

    def __setattr__(self, name: str, value: Any) -> None:
        """
        Sets an attribute on the widget, as `Widget.__setattr__` describes.

        A signature field with an image to draw keeps drawing it, so
        `draw_on_page` can't change until the image is cancelled with
        `value = None`.

        Args:
            name (str): The name of the attribute.
            value (Any): The value of the attribute.

        Raises:
            InvalidInputError: If the value isn't allowed, as
                `Widget.__setattr__` describes.
            InvalidOperationError: If `draw_on_page` changes while the widget
                has an image to draw. It is also a `ValueError`. The error names
                the field.
        """
        if (
            name == "draw_on_page"
            and self.signs_digitally is not None
            and self.__dict__.get("_value") is not None
            and value is not self.draw_on_page
        ):
            # checked first, so the error isn't about the value's type
            Boolean().check(value, f"{field_label(self.name, self)} property '{name}'")
            msg = (
                f"{field_label(self.name, self)} has an image to draw, so "
                "`draw_on_page` can't change. Set `value` to None first."
            )
            raise InvalidOperationValueError(msg)

        super().__setattr__(name, value)

    @property
    def signs_digitally(self) -> bool | None:
        """
        Tells whether filling the field signs the PDF with a digital ID.

        Returns:
            bool | None: True when `draw_on_page` is False, so a digital ID
                signs the field, False when it draws an image, and None for an
                image field, which never signs.
        """
        return not self.draw_on_page

    def assign_value(self, value: Any) -> None:
        """
        Assigns a value from the caller, as `Widget.assign_value` describes.

        A signature field that signs with a digital ID accepts only None,
        since `PdfWrapper.fill` takes the ID, which never becomes the
        widget's value.

        Args:
            value (Any): The value from the caller.

        Raises:
            InvalidInputError: If the value isn't allowed. The error names
                the field.
            InvalidOperationError: If the field signs with a digital ID and
                the value isn't None, or the widget is of a signed PDF, as
                `Widget.assign_value` describes. It is also a `ValueError`. The
                error names the field.
        """
        if value is not None and self.signs_digitally:
            self.check_unsigned("value")
            msg = (
                f"{field_label(self.name, self)} signs with a digital ID, which "
                f"fill() takes, so its value can't be set. {ENABLE_DRAW_ON_PAGE}"
            )
            raise InvalidOperationValueError(msg)

        super().assign_value(value)

    @property
    def value_rule(self) -> ValueRule:
        """
        Returns the rule for the field's values: the image as bytes, a path,
        or a readable object.

        Its schema is a string, the path to the image or digital ID, which is
        what JSON can hold.

        Returns:
            ValueRule: The rule, which also gives the field's schema.
        """
        return ImageValue()

    @property
    def sample_value(self) -> str:
        """
        Returns a sample value for the signature.

        The sample value is used to generate example data for the signature
        field. It is the path to a digital ID file that doesn't exist, or to a
        sample image file when the field draws an image.

        Returns:
            str: A sample value for the signature.
        """
        if self.signs_digitally:
            return expanduser("~/Downloads/sample_digital_id.p12")
        return expanduser("~/Downloads/sample_image.jpg")

    @property
    def stream(self) -> bytes | None:
        """
        Returns the stream of the signature image.

        This method adapts the signature value into image bytes. The value may be
        a path, bytes, or a readable object, which must give bytes, such as a
        file opened in binary mode. When no value is set, None is returned
        so filling can leave the field unchanged.

        Returns:
            bytes | None: The stream of the signature image.

        Raises:
            InvalidInputError: If a readable object gives something other than
                bytes, such as text or None. It is also a `TypeError`.
            OSError: If the path can't be opened, such as `FileNotFoundError`.
            UnusablePathError: If the path can't name a file, such as one with
                a null character. It is also a `ValueError`.
        """
        if self.value is None:
            return None

        return read_bytes(self.value, f"{field_label(self.name, self)} value")


def is_signature_field(widget: Widget | None) -> bool:
    """
    Tells whether a widget is a signature field, signed or drawn.

    An image field is a `Signature` too, but never signs, so this is False
    for it, as for any other widget. The data of a fill can give a signature
    field only once, since which value signs or is drawn would otherwise
    depend on which one was kept.

    Args:
        widget (Widget | None): The widget, or None for no field.

    Returns:
        bool: Whether it is a signature field.
    """
    return isinstance(widget, Signature) and widget.signs_digitally is not None
