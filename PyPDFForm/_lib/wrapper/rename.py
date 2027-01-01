"""
Change the names of form fields, as the Change field name section of the
Modify PDF & form fields page describes.
"""

from __future__ import annotations

from typing import Self

from ..core.errors import (
    InvalidInputValueError,
    InvalidOperationNotImplementedError,
    field_label,
    quote_key,
)
from ..core.rules.properties import FieldName, Integer, String
from ..model.widgets.radio import Radio
from ..operations.inspect import (
    count_widget_occurrences,
    get_key_types,
    get_widget_positions,
)
from ..operations.rename import KeyUpdate, update_widget_keys
from .core import WrapperCore

_FULL_NAME_RENAME_MESSAGE = (
    "Renaming form fields is not supported when use_full_widget_name is True."
)


RENAME_ARGUMENT_RULES = {"new_key": FieldName(), "index": Integer(minimum=0)}
"""The rules of `update_widget_key`'s new key and index, which the CLI's rename schema uses."""


class RenameMethods(WrapperCore):
    """The methods that change the names of form fields."""

    def update_widget_key(self, old_key: str, new_key: str, index: int = 0) -> Self:
        """
        Updates the key (name) of a widget, allowing you to rename form fields.

        This method queues a change to the name of a form field in the PDF. This can be useful for
        standardizing field names or resolving naming conflicts. The queued update is applied when
        `commit_widget_key_updates` is called. Renaming is not supported while full widget names are
        being used for lookup.

        Args:
            old_key (str): The old key of the widget that you want to rename.
            new_key (str): The new key to assign to the widget.
            index (int): The index of the widget if there are multiple widgets with the same
                name (default: 0).

        Returns:
            PdfWrapper: The PdfWrapper object.

        Raises:
            InvalidInputError: Raised when `old_key` is neither a string nor None, the key of a
                field without a name, `new_key` isn't a string, or `index` isn't an integer,
                which is also a `TypeError`, or `new_key` is empty or `index` is negative, which
                is also a `ValueError`. Nothing is queued. Whether the key and index name a
                widget, whether `new_key` is the key of a field of another type, and whether
                another widget of the same field is given another key are checked by
                `commit_widget_key_updates`.
            InvalidOperationError: Raised when the PDF is signed, whatever the
                arguments, which is also a `ValueError`, or when full widget names
                are used for lookup, which is also a `NotImplementedError`.
                Nothing is changed.
        """

        self._check_unsigned("Cannot rename fields")
        if self.use_full_widget_name:
            raise InvalidOperationNotImplementedError(_FULL_NAME_RENAME_MESSAGE)

        if old_key is not None:
            String().check(old_key, "update_widget_key argument 'old_key'")
        for name, value in (("new_key", new_key), ("index", index)):
            RENAME_ARGUMENT_RULES[name].check(
                value, f"update_widget_key argument '{name}'"
            )
        self._keys_to_update.append(KeyUpdate(old_key, new_key, index))
        return self

    def commit_widget_key_updates(self) -> Self:
        """
        Commits deferred widget key updates, applying all queued key renames to the PDF.

        This method applies all widget key updates queued by the `update_widget_key` method. It
        updates the underlying PDF stream with the new key names, rebuilds the widget cache, and
        clears the queue. Renamed widgets are read from the PDF. A renamed field keeps the state
        of the widget its old key gave access to that the PDF doesn't hold, such as a value not
        filled yet or JavaScript, without queuing hooks again, when it is that widget's field. A
        key that gives access to another field after the rename, such as one whose field was
        renamed by index, gets a widget read from the PDF, so that state stays with the field it
        was set on. Each widget of a key can be renamed by its index, and a later rename of the
        same key and index replaces an earlier one. Widgets of one field, such as the kids of a
        named field, share its name, so they must be given the same new key. Once every queued
        rename is made, a new key must not be the key of fields of different
        types, since a key gives access only to the field that comes last; fields of one type can
        share a key, and fields can swap their keys. Form actions that name a renamed field get its
        new name, but JavaScript doesn't. If committing raises, the PDF, widgets, and queue are
        restored.

        Returns:
            PdfWrapper: The PdfWrapper object.

        Raises:
            InvalidInputError: Raised when a queued old key isn't the key of a field, its index
                isn't the index of one of the field's widgets with that key, renames of different
                indices would give widgets of one field different new keys, or a new key would be
                the key of a field of another type. A radio group renames all its options,
                whatever the index, and a field of another type with its key keeps it. It is also a
                `ValueError`. Nothing is changed, and the queue is kept.
            InvalidOperationError: Raised when the PDF is signed, whatever the
                arguments, which is also a `ValueError`, or when full widget names
                are used for lookup, which is also a `NotImplementedError`.
                Nothing is changed.
        """

        self._check_unsigned("Cannot rename fields")
        if self.use_full_widget_name:
            raise InvalidOperationNotImplementedError(_FULL_NAME_RENAME_MESSAGE)

        with self._restore_on_failure():
            self._check_key_updates()
            before = get_widget_positions(self._stream)
            stream, renamed = update_widget_keys(
                self._stream, self.widgets, self._keys_to_update
            )
            self._check_renamed_types(stream, renamed)
            self._stream = stream
            after = get_widget_positions(self._stream)

            for update in self._keys_to_update:
                # only the field the old key gave access to takes its widget's state
                old_key, new_key = update.old_key, update.new_key
                if old_key in before and after.get(new_key) == before[old_key]:
                    self._key_update_tracker[new_key] = old_key
            self._init_helper(
                {key for key in before if key in after and before[key] != after[key]}
            )
            self._keys_to_update = []

        return self

    def _check_key_updates(self) -> None:
        """
        Checks that each queued rename names a widget of the PDF.

        Raises:
            InvalidInputError: If an old key isn't the key of a field, or its
                index isn't the index of one of the field's widgets with that
                key, unless the field is a radio group. It is also a
                `ValueError`.
        """

        occurrences = None
        for update in self._keys_to_update:
            old_key, index = update.old_key, update.widget_index
            widget = self.widgets.get(old_key)
            if widget is None:
                msg = (
                    "update_widget_key argument 'old_key' must be the key of a "
                    f"field, not {old_key!r}."
                )
                raise InvalidInputValueError(msg)
            if isinstance(widget, Radio):
                continue
            if occurrences is None:
                occurrences = count_widget_occurrences(self._stream)
            count = occurrences.get(old_key, 0)
            if index >= count:
                described = "0" if count == 1 else f"from 0 to {count - 1}"
                msg = (
                    f"{field_label(old_key, widget)} has {count} "
                    f"{'widget' if count == 1 else 'widgets'} with its key, so "
                    f"update_widget_key argument 'index' must be {described}, "
                    f"not {index}."
                )
                raise InvalidInputValueError(msg)

    @staticmethod
    def _check_renamed_types(
        stream: bytes, renamed: list[tuple[str, str, type]]
    ) -> None:
        """
        Checks that each new key covers fields of one type once renamed.

        A key gives access only to the field that comes last in the PDF, so
        the fields of another type with that key couldn't be filled or changed
        by it. Fields of one type that share a key are filled and changed
        together, so they are allowed. The PDF is checked with every rename
        made, so fields can swap their keys. The error names the type of the
        field that is renamed, which can differ from the type of the widget
        its old key gives access to, such as when an index renames another
        field with the key.

        Args:
            stream (bytes): The PDF with the renames made.
            renamed (list[tuple[str, str, type]]): The renames made, as
                `update_widget_keys` gives them.

        Raises:
            InvalidInputError: If a new key is the key of fields of different
                types. It is also a `ValueError`.
        """
        types = get_key_types(stream, False)
        for old_key, new_key, kind in renamed:
            kinds = types.get(new_key, {})
            if len(kinds) > 1:
                other = next(each for each in kinds if each is not kind)
                msg = (
                    f"update_widget_key argument 'new_key' of {kind.__name__} "
                    f"field {quote_key(old_key)} must not be the key of a field of "
                    f"another type, such as {other.__name__} field "
                    f"{quote_key(new_key)}."
                )
                raise InvalidInputValueError(msg)
