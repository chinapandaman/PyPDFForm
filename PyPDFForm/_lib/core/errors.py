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

An `OSError` that reading the caller's input or writing the output raises,
such as `FileNotFoundError` for an image path or PIL's `UnidentifiedImageError`
for data that isn't an image, is raised again as an error of a category that
is also an instance of the original error's class, as `translating` describes,
with the original as its cause. So is the `ValueError` that opening or writing
to a path of the caller's raises when the path can't name a file, such as one
with a null character, as `UnusablePathError` describes.

Messages name a field by its key, as `quote_key` writes it, so a key with a
line break stays on one line and no two keys read the same, also in a list.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from functools import cache
from typing import Any, cast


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


class SignedPdfError(InvalidOperationValueError):
    """
    An `InvalidOperationValueError` for a change to a signed PDF.

    The PDF is what can't change, not an argument, so the CLI reports it
    without naming an option. `signed_pdf_error` makes one.
    """


class AppearancesNeededError(InvalidOperationValueError):
    """
    An `InvalidOperationValueError` for a PDF that can't be signed, since PDF
    viewers would draw some of its fields themselves.

    Its message ends with how to fix it in Python, such as
    `GENERATE_APPEARANCES`, which the CLI gives as its option instead.
    """


# how to fix an AppearancesNeededError in Python, which the CLI replaces
GENERATE_APPEARANCES = "To sign it, open the PDF with generate_appearance_streams=True."

# how to draw a file given to a signature field that signs with a digital ID,
# for errors about the ID, since the file can be an image meant for drawing
ENABLE_DRAW_ON_PAGE = "To draw an image, enable `draw_on_page`."


class InvalidOperationNotImplementedError(InvalidOperationError, NotImplementedError):
    """
    An `InvalidOperationError` that is a `NotImplementedError`.
    """


class OutputOSError(OutputError, OSError):
    """
    An `OutputError` that is an `OSError`.
    """


class UnusablePathError(ValueError):
    """
    A path of the caller's that can't name a file, so it can't be opened or
    written.

    Python raises a `ValueError` for a path with a null character, and a
    `UnicodeEncodeError`, which is also one, for a path that the file system's
    encoding can't encode. `fp_or_f_obj_or_stream_to_stream` raises this error
    from the one `open` raises, and `write_path` from the one that resolving
    the path raises, with its message. `translating` raises the original error
    again as it does an `OSError`, as an error of a category that is also an
    instance of the original error's class, with it as its cause. It isn't a
    `PyPDFFormError`, so it only reaches a caller outside such a block.
    """


_OS_ERROR_ATTRIBUTES = ("errno", "strerror", "filename", "filename2")


class _TranslatedError:
    """
    The base of the classes `translated_class` creates.

    Such a class combines a category with the class of an error that another
    library or the operating system raised, such as `FileNotFoundError`. Its
    message is its first argument, also for an `OSError`, whose `errno`,
    `strerror`, and `filename` are copied from the original error but would
    otherwise make up its message. A `UnicodeError`, such as a
    `UnicodeEncodeError`, has the original error's arguments instead, which
    its constructor needs, so its message is kept in `message`. It can be
    pickled, although the class is created at run time.

    Attributes:
        CATEGORY (type): The category, such as `InvalidInputError`.
        ORIGINAL (type): The class of the original error.
        message (str | None): The message of an error whose arguments are the
            original error's, or None when it is the first argument.
    """

    CATEGORY: type[Exception] = Exception
    ORIGINAL: type[Exception] = Exception
    message: str | None = None

    def __str__(self) -> str:
        """
        Gives the message of the error.

        Returns:
            str: `message`, or the first argument of the error when it is None.
        """
        if self.message is not None:
            return self.message
        args = getattr(self, "args", ())
        return str(args[0]) if args else ""

    def __reduce__(self) -> tuple:
        """
        Describes how to pickle the error.

        Returns:
            tuple: The function that creates the error again, its arguments,
                and the error's attributes.
        """
        state = dict(getattr(self, "__dict__", {}))
        if isinstance(self, OSError):
            for name in _OS_ERROR_ATTRIBUTES:
                state[name] = getattr(self, name)
        return (
            _create_translated,
            (self.CATEGORY, self.ORIGINAL, getattr(self, "args", ())),
            state,
        )


@cache
def translated_class(category: type, original: type) -> type:
    """
    Gives the class of a category that is also a class of another library's error.

    Args:
        category (type): The category, such as `InvalidInputError`.
        original (type): The class of the original error, such as
            `FileNotFoundError`.

    Returns:
        type: A subclass of both, which is the same class for the same two.
    """
    return type(
        f"{category.__name__}{original.__name__}",
        (_TranslatedError, category, original),
        {"CATEGORY": category, "ORIGINAL": original, "__module__": __name__},
    )


def _create_translated(category: type, original: type, args: tuple) -> Exception:
    """
    Creates an error of the class that `translated_class` gives, when unpickling.

    Args:
        category (type): The category.
        original (type): The class of the original error.
        args (tuple): The arguments of the error.

    Returns:
        Exception: The error, whose attributes pickling then restores.
    """
    return translated_class(category, original)(*args)


def translate(
    category: type[PyPDFFormError], error: Exception, message: str
) -> PyPDFFormError:
    """
    Gives an error of a category for an error another library raised.

    The new error is an instance of the category and of the original error's
    class, so `except` clauses for either keep working. An `OSError` keeps its
    `errno`, `strerror`, and `filename`. A `UnicodeError` keeps the original
    error's arguments, and so attributes such as the `encoding` and `object`
    of a `UnicodeEncodeError`. Raise it from the original error, so that error
    is its cause.

    Args:
        category (type): The category, such as `InvalidInputError`.
        error (Exception): The original error.
        message (str): The new error's message.

    Returns:
        PyPDFFormError: The new error.
    """
    translated = translated_class(category, type(error))
    if isinstance(error, UnicodeError):
        # its constructor needs the original's arguments, such as the five of a
        # UnicodeEncodeError
        result = translated(*error.args)
        result.message = message
    else:
        result = translated(message)
    if isinstance(error, OSError):
        for name in _OS_ERROR_ATTRIBUTES:
            setattr(result, name, getattr(error, name))
    return result


@contextmanager
def translating(category: type[PyPDFFormError], subject: str) -> Iterator[None]:
    """
    Raises an `OSError` from the block again as an error of a category.

    The new error is described by `translate`, its message is the subject
    followed by the original message, as in
    `Image field 'image': [Errno 2] No such file or directory: 'a.png'`, and
    its cause is the original error. For an `UnusablePathError`, the error it
    was raised from, such as the one `open` raised, is raised again the same
    way, as in `Image field 'image': embedded null byte`. An error PyPDFForm
    raised on purpose, or of another type, such as any other `ValueError`, is
    left as it is.

    Args:
        category (type): The category, such as `InvalidInputError` for
            reading the caller's input or `OutputError` for writing the
            output.
        subject (str): What failed, such as a field's description.

    Yields:
        None: Control returns to the block.

    Raises:
        PyPDFFormError: The new error.
    """
    try:
        yield
    except UnusablePathError as error:
        # the ValueError or UnicodeEncodeError that Python raised for the path
        original = cast("ValueError", error.__cause__)
        raise translate(category, original, f"{subject}: {original}") from original
    except OSError as error:
        # such as an OutputError, which is also an OSError
        if isinstance(error, PyPDFFormError):
            raise
        raise translate(category, error, f"{subject}: {error}") from error


def escape_key(key: Any) -> str:
    """
    Writes a field's key as messages show it without quotes.

    The key is written as Python writes a string, without its quotes: each
    backslash is doubled and each character that doesn't print, such as a
    line break or a tab, is written as its escape, such as `\\n`. So the key
    stays on one line, and two different strings never read the same, such
    as one with a line break and one with a backslash and an `n`.

    Args:
        key (Any): The key of the field, or another key that data gives, such
            as a key of a CLI fill entry.

    Returns:
        str: The key as messages show it.
    """
    text = str(key)
    if text.isprintable() and "\\" not in text:
        return text

    return "".join(
        each if each.isprintable() and each != "\\" else repr(each)[1:-1]
        for each in text
    )


def quote_key(key: Any) -> str:
    """
    Quotes a field's key for a message, as Python writes it.

    A string is written as `repr` writes it, in single quotes, or in double
    quotes when it has a single quote and no double quote, with the
    characters `escape_key` escapes and any quote that would end it written
    as escapes. So no two keys read the same, also in a list of keys, and
    each stays on one line. The key of a field without a name, None without
    full names, is written as `None`, without quotes, so it reads unlike the
    key of a field named `None`.

    Args:
        key (Any): The key of the field.

    Returns:
        str: The quoted key, such as `'test'`, `"it's"` or `None`.
    """
    return repr(str(key)) if isinstance(key, str) else repr(key)


def field_label(key: Any, widget: Any = None) -> str:
    """
    Describes a field for an error message.

    Args:
        key (Any): The key of the field, as the wrapper's widgets are keyed.
        widget (Any): The field's middleware widget, whose type is named, or
            None when its type isn't known. Defaults to None.

    Returns:
        str: The description, such as `Text field 'test'` or `Field 'test'`,
            with the key as `quote_key` writes it.
    """
    if widget is None:
        return f"Field {quote_key(key)}"

    return f"{type(widget).__name__} field {quote_key(key)}"


def signed_pdf_error(action: str) -> SignedPdfError:
    """
    Makes the error for a change to a signed PDF.

    Args:
        action (str): What can't be done, such as `Cannot fill fields`.

    Returns:
        SignedPdfError: The error, which says why and what to do instead.
    """
    return SignedPdfError(
        f"{action}, since the PDF is signed and its signature covers its bytes "
        "as they are. Use an unsigned copy instead."
    )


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

    The message is the first argument, or the `message` of a translated
    error whose arguments are the original error's.

    Args:
        error (PyPDFFormError): The error to change.
        label (str): The field's description, as `field_label` gives it.
    """
    if isinstance(error, _TranslatedError) and error.message is not None:
        error.message = f"{label}: {error.message}"
    else:
        error.args = (f"{label}: {error}", *error.args[1:])
