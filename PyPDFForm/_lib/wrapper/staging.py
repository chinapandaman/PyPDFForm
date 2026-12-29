"""
Apply the queued changes of a `PdfWrapper` to a working copy.

`WrapperStaging` applies the widget hooks, fonts and values that a wrapper
queues, adopts the result once an operation succeeds, and reads the widgets
of the result back. `WrapperCore` builds on it.
"""

from __future__ import annotations

from copy import copy
from io import StringIO
from typing import TYPE_CHECKING, Any, Self, cast

from ..backends.pypdf.adapter import field_writer
from ..core.constants import CHOICES_HOOK, DEFAULT_APPEARANCE_HOOKS, FONT_HOOK
from ..core.errors import InvalidInputValueError, field_label
from ..core.inputs import (
    fp_or_f_obj_or_f_content_to_content,
    get_position,
    readable,
    set_position,
)
from ..model.widgets.base import IN_SIGNED_PDF, FontChange
from ..model.widgets.dropdown import Dropdown
from ..model.widgets.text import Text
from ..operations.font import get_all_available_fonts, get_font_resource_names
from ..operations.inspect import build_widgets
from ..operations.style.hooks import (
    ClearedSelection,
    apply_widget_hooks,
    trigger_widget_hooks,
)
from ..pdf.fields.values import is_unchanged, record_pdf_value
from ..pdf.objects import get_page_count
from ..pdf.versions import get_version

if TYPE_CHECKING:
    from collections.abc import Collection

    from pypdf import PdfWriter

    from ..core.cache import CachedOutput
    from ..core.constants import ScriptHook
    from ..model.widgets import WidgetType


# Only its subclasses use its members, through `self`.
class WrapperStaging:  # pylint: disable=too-few-public-methods
    """
    Applies a wrapper's queued changes to a working copy.

    It declares the state that `WrapperCore` sets up. Its members are private,
    and the topic classes use them through `self`.
    """

    use_full_widget_name: bool
    need_appearances: bool
    generate_appearance_streams: bool
    _last_output: CachedOutput | None = None

    # WrapperCore.__init__ sets these up.
    _stream: bytes
    _encryption: bytes | None
    _original: tuple[bytes, bytes] | None
    _signed_pdf: bytes | None
    _version: str | None
    _baseline_version: str | None
    _font_register_events: list[tuple[str, bytes]]
    _fonts_without_metrics: dict[str, bytes]
    widgets: dict[str | None, WidgetType]
    _full_widget_keys: bool
    _available_fonts: dict[str, str]
    _available_fonts_loaded: bool | None
    _key_update_tracker: dict[str | None, str | None]

    def _read_queued_scripts(self) -> list[tuple[str | None, int, str]]:
        """
        Reads the queued scripts that are readable objects, leaving them queued.

        Each object is moved back to its position before reading. One that
        can't be moved back, such as a pipe, can't be read again, so the text
        that was read is queued in its place. Both are done even when reading
        another object raises, so reading can be tried again.

        Returns:
            list[tuple[str | None, int, str]]: For each script, the key of its
                widget, its index in the widget's queue, and its text.
        """

        positions = {}
        result = []
        try:
            for key, widget in self.widgets.items():
                for index, (_, value) in enumerate(widget.hooks_to_trigger):
                    if readable(value):
                        if id(value) not in positions:
                            positions[id(value)] = (value, get_position(value))
                        text = fp_or_f_obj_or_f_content_to_content(value)
                        result.append((key, index, text))
        finally:
            kept = {
                each
                for each, (value, position) in positions.items()
                if set_position(value, position)
            }
            for key, index, text in result:
                hooks = self.widgets[key].hooks_to_trigger
                hook, value = hooks[index]
                if id(value) not in kept:
                    hooks[index] = (cast("ScriptHook", hook), StringIO(text))

        return result

    def _install_scripts(self, scripts: list[tuple[str | None, int, str]]) -> None:
        """Give each queued script its own reader without changing shared lists."""
        copied = set()
        for key, index, text in scripts:
            widget = self.widgets[key]
            if key not in copied:
                widget.hooks_to_trigger = list(widget.hooks_to_trigger)
                copied.add(key)
            hook, _ = widget.hooks_to_trigger[index]
            widget.hooks_to_trigger[index] = (cast("ScriptHook", hook), StringIO(text))

    def _init_helper(self, repointed: Collection[str | None] = ()) -> None:
        """
        Helper method to initialize widgets.

        This method is called during initialization and after certain operations
        that modify the PDF content (e.g., filling, creating widgets, updating keys).
        It rebuilds the widget dictionary and invalidates the lazily loaded font cache.
        Fields no longer in the PDF are dropped. Existing widget objects are kept
        for keys that remain, since queued hooks were already applied to the PDF
        and their properties match it, unless the key gives access to another
        field than before. A renamed widget is built from the PDF and takes the
        state the PDF doesn't hold from the widget it replaces, with
        `Widget.copy_unread_state`.

        The widgets of a signed PDF are marked, so that they reject changes,
        as `Widget.__setattr__` describes.

        Args:
            repointed (Collection[str | None]): Keys that remain but give access to
                another field than before, such as after renaming the field a
                key gave access to by index. Their widgets are built from the
                PDF rather than kept.
        """

        self._available_fonts_loaded = False
        stream = self._read()
        full_widget_keys = self.use_full_widget_name
        new_widgets = build_widgets(stream, full_widget_keys) if stream else {}
        for k, v in new_widgets.items():
            if k in self.widgets and k not in repointed:
                new_widgets[k] = self.widgets[k]
            elif (
                k in self._key_update_tracker
                and self._key_update_tracker[k] in self.widgets
            ):
                v.copy_unread_state(self.widgets[self._key_update_tracker[k]])
        self._key_update_tracker = {}
        if self._signed_pdf is not None:
            for widget in new_widgets.values():
                widget.__dict__[IN_SIGNED_PDF] = True

        self.widgets = new_widgets
        self._full_widget_keys = full_widget_keys

    @property
    def _generates_appearances(self) -> bool:
        """
        Whether `read()` generates appearance streams.

        It does only when both `need_appearances` and
        `generate_appearance_streams` are enabled, so filling and property
        changes keep the appearances that the generator draws in only then.

        Returns:
            bool: True if appearance streams are generated.
        """
        return bool(self.need_appearances and self.generate_appearance_streams)

    def _ensure_available_fonts_loaded(self) -> dict:
        """
        Loads AcroForm fonts from the PDF stream the first time they are needed.

        Custom fonts registered through `register_font` are stored in the same
        mapping, so loading updates the existing dictionary instead of replacing it.
        A registered name keeps its registered font when a font in the PDF has the
        same name.

        Returns:
            dict: A mapping from font names to internal PDF font identifiers.
        """

        if not self._available_fonts_loaded:
            if self._stream:
                registered = {each[0] for each in self._font_register_events}
                self._available_fonts.update(
                    {
                        k: v
                        for k, v in get_all_available_fonts(self._stream).items()
                        if k not in registered
                    }
                )
            self._available_fonts_loaded = True

        return self._available_fonts

    def _recorded_version(self) -> str | None:
        """
        Returns the PDF version read from the template or set by `change_version`.

        When the template has no supported header, the version is read from the
        stored PDF stream instead, without applying pending widget changes.

        Returns:
            str | None: The recorded PDF version, before any raise for features
                that operations added.
        """

        return self._version if self._version is not None else get_version(self._stream)

    def _stage_updates(
        self, cleared: list[ClearedSelection] | None = None, for_fill: bool = False
    ) -> tuple[Self | None, PdfWriter | None]:
        """Apply queued properties to copies, discarding a rejected batch."""
        pending = {
            key: widget
            for key, widget in self.widgets.items()
            if widget.hooks_to_trigger
        }
        if not pending:
            return None, None
        # pylint: disable=W0212
        staged: Self = copy(self)
        staged._available_fonts = self._available_fonts.copy()
        staged.widgets = {key: copy(widget) for key, widget in pending.items()}
        try:
            staged._install_scripts(self._read_queued_scripts())
            writer = staged._apply_queued_updates(cleared, for_fill)
        except Exception:
            for widget in pending.values():
                widget.revert_property_updates()
            raise
        return staged, writer

    def _adopt_updates(self, staged: Self, keys: Collection[str | None]) -> None:
        """Publish the applied hooks on the original widget objects."""
        # pylint: disable=W0212
        if staged._stream is not self._stream:
            self._stream = staged._stream
        self._available_fonts = staged._available_fonts
        self._available_fonts_loaded = staged._available_fonts_loaded
        for key in keys:
            self.widgets[key].restore_state(vars(staged.widgets[key]))

    def _read(self) -> bytes:
        """Commit queued properties and return the stored PDF."""
        self._apply_queued_updates(None, False)
        return self._stream

    def _apply_queued_updates(
        self, cleared: list[ClearedSelection] | None, for_fill: bool
    ) -> PdfWriter | None:
        """
        Applies queued widget hooks and returns the styled writer for a batched fill.

        Font hooks receive the resource name of the registered or existing
        font. After the hooks run, `_read_back` reads each changed font and
        the selection of each dropdown whose choices were replaced.
        After read-back the hook queues are cleared. A fill can
        take ownership of the styled writer and store the bytes after it
        applies the values. Otherwise the wrapper stores the changed bytes
        here. If a hook or reading back raises, every widget's
        queued hooks are discarded and their properties are restored to their
        committed values, so the stream and widgets are unchanged and later
        reads do not retry the failed updates.

        Args:
            cleared (list[ClearedSelection] | None): Where to collect the
                dropdown fields whose cleared selection still inherits a value,
                instead of raising, as `trigger_widget_hooks` describes.
            for_fill (bool): Keep default appearance edits on the fill writer.
                The enclosing operation restores the widgets if filling fails.

        Returns:
            PdfWriter | None: The styled writer when serialization is deferred.

        Raises:
            Exception: Any error raised while applying a hook or reading
                back is re-raised after the queued updates are reverted.
        """

        widgets_with_hooks = [
            widget for widget in self.widgets.values() if widget.hooks_to_trigger
        ]

        writer = None
        if widgets_with_hooks:
            font_widgets = self._queue_font_changes(widgets_with_hooks)
            chosen = {
                id(widget): widget
                for widget in widgets_with_hooks
                if any(hook == CHOICES_HOOK for hook, _ in widget.hooks_to_trigger)
            }
            # a None the PDF holds, not one assigned over its selection
            unselected = {
                key
                for key, widget in chosen.items()
                if widget.value is None and is_unchanged(widget)
            }

            # the changed PDF and what is read back from it are committed
            # only when both succeed
            try:
                full_names = self.use_full_widget_name
                if for_fill and all(
                    hook in DEFAULT_APPEARANCE_HOOKS
                    for widget in widgets_with_hooks
                    for hook, _ in widget.hooks_to_trigger
                ):
                    writer = field_writer(self._stream)
                    apply_widget_hooks(
                        writer,
                        self.widgets,
                        full_names,
                        self._generates_appearances,
                        cleared,
                    )
                    stream = writer
                else:
                    stream = trigger_widget_hooks(
                        self._stream,
                        self.widgets,
                        full_names,
                        self._generates_appearances,
                        cleared,
                    )
                # after the hooks, which reject a font that isn't a PDF name
                self._check_font_changes(font_widgets)
                read_back = self._read_back(stream, font_widgets, chosen)
            except Exception:
                for widget in self.widgets.values():
                    widget.revert_property_updates()
                raise

            if isinstance(stream, bytes):
                self._stream = stream
            for widget in self.widgets.values():
                self._commit_read_back(
                    widget, read_back.get(id(widget), {}), id(widget) in unselected
                )
                widget.clear_property_updates()

        return writer

    def _queue_font_changes(self, widgets: list) -> dict:
        """
        Passes each queued font change the resource name its font has.

        Only fonts being changed are looked up, so a font read from the PDF that
        has the name of a registered font, such as `Courier`, is left as it is.
        Each font hook gets a `FontChange` with the assigned name and the
        resource name of the registered font or font of the PDF with that name,
        which the hook uses unless the annotation already uses the font.

        Args:
            widgets (list): The widgets with queued hooks.

        Returns:
            dict: The widgets with a queued font change, by `id`.
        """
        font_widgets = {
            id(widget): widget
            for widget in widgets
            if any(hook == FONT_HOOK for hook, _ in widget.hooks_to_trigger)
        }
        for widget in font_widgets.values():
            widget.hooks_to_trigger = [
                (
                    hook,
                    FontChange(value, self._font_resource(value))
                    if hook == FONT_HOOK
                    else value,
                )
                for hook, value in widget.hooks_to_trigger
            ]

        return font_widgets

    def _check_font_changes(self, font_widgets: dict) -> None:
        """
        Checks that each font resource name assigned to a field exists.

        A font starting with a slash that isn't a registered font or font of
        the PDF is used as the resource name in the field's default
        appearance, so it must be a font resource of the PDF's AcroForm, or
        the font the field uses in the PDF, as for a created field in
        `_check_font_resources`. Other fonts that aren't found are rejected
        when the font change is applied.

        Args:
            font_widgets (dict): The widgets with a queued font change, by
                `id`, as `_queue_font_changes` gives them.

        Raises:
            InvalidInputError: If such a font is neither. It is also a
                `ValueError`.
        """

        resources = None
        for widget in font_widgets.values():
            for hook, change in widget.hooks_to_trigger:
                font = _get_unresolved_font(widget, hook, change)
                if font is None:
                    continue
                if resources is None:
                    resources = get_font_resource_names(self._stream)
                if font not in resources:
                    msg = (
                        f"{field_label(widget.name, widget)} property 'font' must "
                        "be a registered font, a font of the PDF, or the resource "
                        f"name of a font of the PDF, not {font!r}."
                    )
                    raise InvalidInputValueError(msg)

    def _page_count(self) -> int:
        """
        Counts the pages of the PDF, for the operations that check pages.

        Returns:
            int: The number of pages, 0 for a wrapper without a PDF.
        """

        return get_page_count(self._stream)

    def _font_resource(self, name: str) -> str | None:
        """
        Looks up the resource name of the registered font or font of the PDF
        with a name.

        A name that is itself the resource name of a font, such as `/Helv`,
        isn't looked up, so it is used as a resource name.

        Args:
            name (str): The font's name, as assigned to a field's `font`.

        Returns:
            str | None: The resource name, such as `/F1`, or None if no
                registered font or font of the PDF has the name.
        """

        available_fonts = self._ensure_available_fonts_loaded()
        if name in available_fonts and name not in available_fonts.values():
            return available_fonts[name]
        return None

    def _read_back(
        self, stream: bytes | PdfWriter, font_widgets: dict, chosen: dict
    ) -> dict:
        """
        Reads fonts and selections from the working writer or the changed PDF bytes.

        Each annotation's font hook decides by its own `/DA`, so the widgets of
        a field can get different fonts, and the key gives access to the last.
        The selection of a dropdown whose choices were replaced is read the
        same way.

        Args:
            stream (bytes | PdfWriter): The PDF with the changes applied.
            font_widgets (dict): The widgets whose font was changed, by `id`.
            chosen (dict): The dropdowns whose choices were replaced, by `id`.

        Returns:
            dict: The `font` or `value` read back for each of those widgets,
                by `id`.
        """
        if not font_widgets and not chosen:
            return {}

        written = build_widgets(stream, self.use_full_widget_name)
        result = {}
        for key, widget in self.widgets.items():
            # a key the PDF no longer has keeps the widget's attributes
            new = written.get(key, widget)
            if id(widget) in font_widgets and isinstance(widget, (Text, Dropdown)):
                result.setdefault(id(widget), {})["font"] = (
                    new.font if isinstance(new, (Text, Dropdown)) else widget.font
                )
            if id(widget) in chosen:
                result.setdefault(id(widget), {})["value"] = new.value

        return result

    @staticmethod
    def _commit_read_back(widget: Any, read: dict, unselected: bool) -> None:
        """
        Gives a widget what `_read_back` read for it.

        A font replaces the widget's. A dropdown without a selection, as the
        PDF held none, takes the selection read back, which its value can name
        among the new choices. The selection read back is recorded as the
        PDF's value, as `record_pdf_value` describes, so the next fill doesn't
        write a dropdown that has it, such as to the other fields with its
        key, whose selections moved on their own, and writes one that doesn't.

        Args:
            widget (Any): The middleware widget.
            read (dict): The `font` or `value` read back for it.
            unselected (bool): Whether it is a dropdown whose None the PDF
                held, as opposed to one assigned over the PDF's selection.
        """
        if "font" in read:
            widget.__dict__["font"] = read["font"]
        if "value" in read:
            if unselected:
                widget.__dict__["_value"] = read["value"]
            record_pdf_value(widget, read["value"])
            widget.held_value = read["value"]


def _get_unresolved_font(widget: Any, hook: str, change: Any) -> str | None:
    """
    Gets the font of a queued font change that must be a font resource of the PDF.

    Args:
        widget (Any): The widget whose change is queued.
        hook (str): The change's hook.
        change (Any): The change's value, a `FontChange` for the font hook.

    Returns:
        str | None: The font, for a font change to a font starting with a
            slash that no font has as its resource name and that the field
            doesn't already use, or else None.
    """
    font = change.name if hook == FONT_HOOK else None
    if (
        font is None
        or not font.startswith("/")
        or change.resource is not None
        or font == widget.committed_value("font")
    ):
        return None
    return font
