"""
Remove form fields, as the Remove form fields section of the Modify PDF & form
fields page describes.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Self

from ..core.errors import InvalidInputTypeError
from ..operations.remove import remove_widgets_by_keys
from .core import WrapperCore


class RemoveMethods(WrapperCore):
    """The method that removes form fields."""

    def remove_fields(self, keys: list[str]) -> Self:
        """
        Removes form fields from the PDF by their keys.

        This method removes any fields whose keys are included in `keys` and
        refreshes the wrapper's widget metadata after the PDF stream is updated.
        Keys use the same names as `widgets` and also match fields without a
        widget on any page. Removed fields are taken off their pages and out of
        the PDF's form fields and calculation order. Reset, submit, and hide
        actions stop naming them. An action left with no field to act on does
        nothing, and is removed unless other actions run with it; JavaScript
        is not changed. Objects that only removed fields used are dropped from
        the PDF. Keys that match no field are ignored. If removal
        raises, the PDF and widgets are restored.

        Args:
            keys (list[str]): A list of form field keys to remove.

        Returns:
            PdfWrapper: The `PdfWrapper` object, allowing for method chaining.

        Raises:
            InvalidInputError: If `keys` is a string or isn't iterable, or a key
                is neither a string nor None, the key of a field without a
                name. It is also a `TypeError`. Nothing is changed.
            UnsupportedFeatureError: If the `/Parent` chain of a field or widget
                to remove has a cycle. The error names the field and is also a
                `ValueError`.
            InvalidOperationError: If the PDF is signed, whatever the arguments.
                Nothing is changed. It is also a `ValueError`.
        """

        self._check_unsigned("Cannot remove fields")
        keys = _check_keys(keys, "remove_fields argument 'keys'")
        with self._restore_on_failure(defer=True):
            self._stream = remove_widgets_by_keys(
                self._stream, keys, self.use_full_widget_name
            )
            self._init_helper()

        return self


def _check_keys(keys: Any, subject: str) -> list:
    """
    Checks the keys given to an operation that takes field keys.

    Args:
        keys (Any): The keys, any iterable but a string, bytes, or a mapping.
        subject (str): What the keys are, for errors.

    Returns:
        list: The keys.

    Raises:
        InvalidInputError: If `keys` isn't such an iterable, or a key is
            neither a string nor None, the key of a field without a name. It
            is also a `TypeError`.
    """
    msg = f"{subject} must be a list, tuple, or other iterable of keys, not {type(keys).__name__}."
    if isinstance(keys, (str, bytes, bytearray, Mapping)):
        raise InvalidInputTypeError(msg)
    try:
        result = list(keys)
    except TypeError as error:
        raise InvalidInputTypeError(msg) from error
    for i, each in enumerate(result):
        if each is not None and not isinstance(each, str):
            msg = f"{subject} item {i} must be a string, not {type(each).__name__}."
            raise InvalidInputTypeError(msg)
    return result
