"""
A module for handling deprecation notices within the PyPDFForm library.

This module provides utility functions to issue standard DeprecationWarning
messages, ensuring consistency across the library when notifying users of
deprecated features. It also rejects keyword arguments that are unsupported
or were removed after deprecation.
"""

from collections.abc import Callable, Mapping, Sequence
from functools import wraps
from typing import Any
from warnings import warn

from .errors import InvalidInputTypeError

_DEPRECATION_NOTICE = "{} will be deprecated soon."
_DEPRECATION_REPLACE_NOTICE = "Use {} instead."
_UNEXPECTED_KWARG_NOTICE = "{}() got an unexpected keyword argument '{}'."
_REMOVED_KWARG_NOTICE = "It was removed in PyPDFForm {}. {}"
_SUPPORTED_KWARGS_NOTICE = "Supported keyword arguments: {}."
# method name -> removed keyword -> (version removed, migration guidance)
_REMOVED_KWARGS = {
    "__init__": {
        "preserve_metadata": (
            "6.0.0",
            "Remove it; input PDF metadata is preserved automatically.",
        ),
    },
    "fill": {
        "flatten": (
            "6.0.0",
            "Use readonly=True to make fields read-only; there is no form-flattening replacement.",
        ),
    },
}


def deprecation_notice(to_replace: str, param: str = "") -> Callable:
    """
    Issues a DeprecationWarning when a deprecated method is called. Can also be called
    directly within a method to emit deprecation warnings conditionally.

    Args:
        to_replace (str): The name of the method to use instead.
        param (str): Optional parameter name to include in the deprecation notice.

    Returns:
        callable: A decorator function. The decorator has an `emit_notice` method
            that can be called directly within a method body for conditional emission.

    Examples:
        As a decorator (emits on every call)::

            @deprecation_notice(to_replace="new_method")
            def old_method(self):
                pass

        As a decorator with a parameter (emits on every call)::

            @deprecation_notice(to_replace="old_method.new_param.", param="old_param")
            def old_method(self, old_param=None):
                pass

        Conditionally within a method body::

            def my_method(self, use_legacy=False):
                if use_legacy:
                    notice = deprecation_notice(to_replace="", param="use_legacy")
                    notice.emit_notice(self, "my_method")
                    # legacy logic here
    """

    def _emit(class_name: str, method_name: str, stacklevel: int):
        to_deprecate = (
            f"{class_name}.{method_name}.{param}"
            if param
            else f"{class_name}.{method_name}"
        )
        notice = _DEPRECATION_NOTICE.format(to_deprecate)
        if to_replace:
            replacement = f"{class_name}.{to_replace}"
            notice = f"{notice} {_DEPRECATION_REPLACE_NOTICE.format(replacement)}"
        warn(notice, DeprecationWarning, stacklevel=stacklevel)

    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(*args, **kwargs):
            _emit(args[0].__class__.__name__, func.__name__, stacklevel=3)
            return func(*args, **kwargs)

        return wrapper

    def emit_notice(obj, method_name: str):
        _emit(obj.__class__.__name__, method_name, stacklevel=4)

    decorator.emit_notice = emit_notice
    return decorator


def reject_unsupported_kwargs(
    obj: Any, method_name: str, kwargs: Mapping[str, object], supported: Sequence[str]
) -> None:
    """
    Raises a TypeError for the first keyword argument a method does not support.

    The message names the keyword like Python's own unexpected-keyword error.
    Keywords listed for the method in `_REMOVED_KWARGS` add the version that
    removed them and their migration guidance; other keywords list the
    supported ones.

    Args:
        obj (Any): The object whose method received the keyword arguments.
        method_name (str): The method name, such as "__init__" or "fill".
        kwargs (Mapping[str, object]): The keyword arguments passed to the method.
        supported (Sequence[str]): The keyword arguments the method supports.

    Raises:
        InvalidInputError: If any keyword argument is not supported. It is
            also a `TypeError`.
    """

    name = obj.__class__.__name__
    if method_name != "__init__":
        name = f"{name}.{method_name}"
    removed = _REMOVED_KWARGS.get(method_name, {})

    for key in kwargs:
        if key not in supported:
            msg = _UNEXPECTED_KWARG_NOTICE.format(name, key)
            if key in removed:
                msg = f"{msg} {_REMOVED_KWARG_NOTICE.format(*removed[key])}"
            else:
                msg = f"{msg} {_SUPPORTED_KWARGS_NOTICE.format(', '.join(supported))}"
            raise InvalidInputTypeError(msg)
