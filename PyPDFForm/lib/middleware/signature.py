# -*- coding: utf-8 -*-
# pyright: reportArgumentType=error, reportIndexIssue=error, reportOperatorIssue=error
# pyright: reportGeneralTypeIssues=error, reportAttributeAccessIssue=error
"""
Module representing a signature widget.

This module defines the Signature class, which is a subclass of the
Widget class. It represents a signature form field in a PDF document,
allowing users to add their signature as an image.
"""

from os import PathLike
from os.path import expanduser

from ..adapter import Readable, fp_or_f_obj_or_stream_to_stream
from ..errors import InvalidInputTypeError, field_label
from .base import Widget
from .rules import Boolean, ImageValue, ValueRule


class Signature(Widget[bytes | str | PathLike | Readable[bytes]]):
    """
    Represents a signature widget.

    The Signature class provides a concrete implementation for
    signature form fields. It inherits from the Widget class, preserves image
    aspect ratio by default, and adapts the field value into an image byte stream
    when the PDF is filled. The `preserve_aspect_ratio` setting exists only on
    the widget and is kept when the widget is rebuilt, such as after renaming.
    It takes True or False.
    """

    LOCAL_SETTINGS = frozenset({"preserve_aspect_ratio"})
    SETTING_RULES = {"preserve_aspect_ratio": Boolean()}
    preserve_aspect_ratio: bool = True

    @property
    def value_rule(self) -> ValueRule:
        """
        Returns the rule for the field's values: the image as bytes, a path,
        or a readable object.

        Its schema is a string, the path to the image, which is what JSON
        can hold.

        Returns:
            ValueRule: The rule, which also gives the field's schema.
        """
        return ImageValue()

    @property
    def sample_value(self) -> str:
        """
        Returns a sample value for the signature.

        The sample value is used to generate example data for the
        signature field. It returns the path to a sample image file.

        Returns:
            str: A sample value for the signature.
        """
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
        """
        if self.value is None:
            return None

        data = fp_or_f_obj_or_stream_to_stream(self.value)
        if not isinstance(data, bytes):
            msg = (
                f"{field_label(self.name, self)} value must give bytes when "
                f"read, not {type(data).__name__}."
            )
            raise InvalidInputTypeError(msg)
        return data
