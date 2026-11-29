# -*- coding: utf-8 -*-
"""
Errors raised by PyPDFForm.

Every error PyPDFForm raises on purpose is a `PyPDFFormError`, in one of four
categories:

- `InvalidInputError`: A value or argument from the caller is wrong, whatever
  the PDF contains.
- `UnsupportedFeatureError`: The PDF has content that PyPDFForm can't process
  for the operation, whether it is malformed or a feature PyPDFForm doesn't
  support. Changing the arguments doesn't help.
- `InvalidOperationError`: The arguments and the PDF are valid, but the
  operation isn't allowed, such as renaming fields when using full names.
- `OutputError`: Writing the result failed.

Each error is also an instance of the built-in exception that PyPDFForm raised
for it before these categories existed, such as `ValueError`, so existing
`except` clauses keep working. The classes that combine a category with a
built-in exception, such as `InvalidInputValueError`, are what PyPDFForm
raises; catch the category or the built-in exception instead of them.
"""

from contextlib import contextmanager
from typing import Any, Iterator


class PyPDFFormError(Exception):
    """
    Base class of the errors PyPDFForm raises on purpose.

    Errors of other types, such as a `KeyError` from a backend library, are
    not wrapped, so unexpected errors stay visible.
    """


class InvalidInputError(PyPDFFormError):
    """
    A value or argument from the caller is wrong, whatever the PDF contains.

    Examples are an unknown keyword argument, a coordinate that isn't a
    number, a choice index out of range, or a property that the field's type
    doesn't support.
    """


class UnsupportedFeatureError(PyPDFFormError):
    """
    The PDF has content that PyPDFForm can't process for the operation.

    The content can be malformed, such as fields whose `/Parent` chain loops
    back on itself, or a feature PyPDFForm doesn't support, such as a default
    appearance (`/DA`) it can't change. Changing the arguments doesn't help.
    """


class InvalidOperationError(PyPDFFormError):
    """
    The arguments and the PDF are valid, but the operation isn't allowed.

    Examples are renaming fields when using full names, or removing an entry
    that a parent field shared with other fields sets.
    """


class OutputError(PyPDFFormError):
    """
    Writing the result failed, such as to a destination that isn't a regular file.
    """


class InvalidInputValueError(InvalidInputError, ValueError):
    """
    An `InvalidInputError` that is a `ValueError`.
    """


class InvalidInputTypeError(InvalidInputError, TypeError):
    """
    An `InvalidInputError` that is a `TypeError`.
    """


class InvalidInputAttributeError(InvalidInputError, AttributeError):
    """
    An `InvalidInputError` that is an `AttributeError`.
    """


class UnsupportedFeatureValueError(UnsupportedFeatureError, ValueError):
    """
    An `UnsupportedFeatureError` that is a `ValueError`.
    """


class InvalidOperationValueError(InvalidOperationError, ValueError):
    """
    An `InvalidOperationError` that is a `ValueError`.
    """


class InvalidOperationNotImplementedError(InvalidOperationError, NotImplementedError):
    """
    An `InvalidOperationError` that is a `NotImplementedError`.
    """


class OutputOSError(OutputError, OSError):
    """
    An `OutputError` that is an `OSError`.
    """


def field_label(key: Any, widget: Any = None) -> str:
    """
    Describes a field for an error message.

    Args:
        key (Any): The key of the field, as the wrapper's widgets are keyed.
        widget (Any): The field's middleware widget, whose type is named, or
            None when its type isn't known. Defaults to None.

    Returns:
        str: The description, such as `Text field 'test'` or `Field 'test'`.
    """
    if widget is None:
        return f"Field '{key}'"

    return f"{type(widget).__name__} field '{key}'"


@contextmanager
def naming_field(label: str) -> Iterator[None]:
    """
    Adds a field's description to the `PyPDFFormError` raised in the block.

    The description is prepended to the message, as in
    `Text field 'test': Cannot change /DA: ...`. The error keeps its type,
    traceback, and cause. Errors of other types are left as they are.

    Args:
        label (str): The field's description, as `field_label` gives it.

    Yields:
        None: Control returns to the block.

    Raises:
        PyPDFFormError: The error raised in the block, with the description.
    """
    try:
        yield
    except PyPDFFormError as error:
        name_field(error, label)
        raise


def name_field(error: PyPDFFormError, label: str) -> None:
    """
    Prepends a field's description to the message of an error.

    Args:
        error (PyPDFFormError): The error to change.
        label (str): The field's description, as `field_label` gives it.
    """
    error.args = (f"{label}: {error}", *error.args[1:])
