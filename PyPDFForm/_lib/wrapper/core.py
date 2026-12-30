"""
Hold the state of a `PdfWrapper`: opening a PDF, checking user parameters,
copying and pickling a wrapper, restoring it when an operation fails, and
producing its output with its version, encryption and appearance streams.

Each topic class, such as `FillMethods`, subclasses `WrapperCore`, and
`PdfWrapper` combines them.
"""

from __future__ import annotations

from contextlib import contextmanager
from copy import copy, deepcopy
from functools import cached_property
from typing import TYPE_CHECKING, Any, BinaryIO, Self, TypedDict, Unpack, get_args

from ..appearance.streams import appearance_streams_handler
from ..core.cache import cache
from ..core.constants import ScriptHook
from ..core.deprecation import reject_unsupported_kwargs
from ..core.errors import InvalidInputError, signed_pdf_error, translating
from ..core.inputs import read_bytes, readable
from ..core.rules.properties import Boolean, String
from ..operations.font import add_font_metrics
from ..operations.output import sync_acroform_fields
from ..operations.style.hooks import (
    ClearedSelection,
    check_cleared_selections,
    trigger_widget_hooks,
)
from ..pdf.fields.graph import FieldGraph
from ..pdf.form_fonts import load_form
from ..pdf.versions import (
    can_need_newer_version,
    get_catalog_version,
    get_newest_version,
    get_output_version,
    get_required_version,
    get_version,
    set_version,
)
from .staging import WrapperStaging

if TYPE_CHECKING:
    from collections.abc import Iterator
    from os import PathLike

    from pypdf import PdfWriter

    from ..operations.blank import BlankPage


_JAVASCRIPT_HOOKS = frozenset(get_args(ScriptHook))


# widget property hooks that can add or remove a feature above: comb (1.5),
# tooltips (/TU), and JavaScript actions; PdfWrapper.version applies them to
# a copy of the PDF while they are queued
FEATURE_HOOKS = (
    frozenset({"update_text_field_comb", "update_field_tooltip"}) | _JAVASCRIPT_HOOKS
)


class WrapperArguments(TypedDict, total=False):
    """Optional settings accepted when opening a form."""

    use_full_widget_name: bool
    need_appearances: bool
    generate_appearance_streams: bool
    title: str | None


# The document, font registrations and queued changes stay together for rollback.
class WrapperCore(WrapperStaging):  # pylint: disable=too-many-instance-attributes
    """
    Holds a wrapper's state, copying, rollback and output.

    It builds on the staging of `WrapperStaging`. The topic classes
    subclass it and use its private members through `self`, and `PdfWrapper`
    combines them.
    """

    USER_PARAMS = [
        ("use_full_widget_name", False),
        ("need_appearances", False),
        ("generate_appearance_streams", False),
        ("title", None),
    ]
    USER_PARAM_RULES = {
        "use_full_widget_name": Boolean(),
        "need_appearances": Boolean(),
        "generate_appearance_streams": Boolean(),
        "title": String(),
    }

    def __init__(
        self,
        template: bytes | str | PathLike | BinaryIO | BlankPage = b"",
        **kwargs: Unpack[WrapperArguments],
    ) -> None:
        """
        Constructor method for the `PdfWrapper` class.

        Initializes a new `PdfWrapper` object with the given template PDF and optional keyword
        arguments. The template is normalized to bytes and existing widgets are loaded
        immediately.
        Widgets and their parent fields stored inline, as earlier versions of PyPDFForm
        could save them, are first shared with the form's field tree, so that later
        operations change one object. Before that, a font of the form whose name
        isn't UTF-8, such as `/#BA#DA` in GBK, gets a plain name such as `/F1`, and
        so do the fields that use it, since writing the PDF would change its name
        and the fields would lose their font.
        The template's encryption is kept, so that `read()` encrypts its output the same way.
        While nothing changes an encrypted template, `read()` returns its original bytes.
        A template with a field that holds a signature is signed. `read()` returns its
        bytes as they are, and every change to it is rejected, since it would invalidate
        the signature. Signature flags (`/SigFlags`), a signature field without a value
        and usage rights (`/Perms`) alone don't make a PDF signed, and finding a signature
        doesn't check that it is valid.
        Omitting the template, or passing empty bytes or an empty stream, creates an empty
        wrapper; a missing path raises instead.
        The PDF version is read from the template's header before the `title` keyword
        is applied, so output keeps it after operations that rewrite the PDF. The
        version that the template's own content requires is recorded too, so only
        newer features that operations add raise the output's version.
        The title and document-open JavaScript remain in the PDF stream and are read
        lazily when their properties are accessed. A non-None `title` keyword updates
        the title in the PDF stream; None leaves the template's title unchanged. Enabling
        `generate_appearance_streams` also enables `need_appearances`.

        Args:
            template (bytes | str | PathLike | BinaryIO | BlankPage): The template PDF, provided
                as either:
                - bytes: The raw PDF data as a byte string.
                - str | PathLike: The file path to the PDF.
                - BinaryIO: An open file-like object containing the PDF data.
                - BlankPage: A blank page object.
                Defaults to an empty byte string (b"").
            **kwargs: Additional keyword arguments to configure the `PdfWrapper`.
                These arguments are used to set the user-configurable parameters defined in
                `USER_PARAMS`.
                For example: `use_full_widget_name=True` or `need_appearances=False`.

        Raises:
            InvalidInputError: If a keyword argument is not in `USER_PARAMS`, its value is of
                the wrong type, such as `need_appearances="no"`, the template type is
                unsupported, or a readable template gives something other than bytes, such as
                text or None, which is also a `TypeError`. If the template path cannot be opened,
                it is also the `OSError` that opening it raised, such as `FileNotFoundError`,
                which is its cause. If the path can't name a file, such as one with a null
                character, it is also a `ValueError`, and the error opening it raised is its cause.
            UnsupportedFeatureError: If the PDF reader reports damage or requires a password to open
                the template. You can catch the original exception type, such as pypdf's
                `PdfStreamError` for a truncated PDF. The original exception is the cause.
                If a field has invalid flags (`/Ff`), the error names the field and is also
                a `ValueError`.
            InvalidOperationError: If the template is signed and `title` isn't None. It
                is also a `ValueError`.
        """

        super().__init__()
        reject_unsupported_kwargs(
            self, "__init__", kwargs, [each[0] for each in self.USER_PARAMS]
        )
        subject = "PdfWrapper argument 'template'"
        with translating(InvalidInputError, subject):
            template_stream = read_bytes(template, subject)
        self._stream, self._encryption, original, signed = load_form(template_stream)
        # the stream as loaded and the original encrypted bytes; while the
        # stream is still this one, read() returns the original bytes, which
        # a signature can cover. Not when loading changed the PDF, such as by
        # renaming its fonts. A new stream lets them go, as __setattr__ says
        self._original = (self._stream, original) if original is not None else None
        # the bytes of a signed PDF, which read() returns as they are, since
        # its signatures cover them; nothing may change them
        self._signed_pdf = template_stream if signed else None
        self.widgets = {}
        # use_full_widget_name as of building the widgets, since it can change
        self._full_widget_keys = False

        self._version = get_version(self._stream)  # before PDF writers rewrite it
        # what the template's own content requires; read() raises the version
        # only for newer features, so a header that understates it is kept
        self._baseline_version = (
            get_required_version(self._stream)
            if can_need_newer_version(self._version)
            else None
        )
        self._available_fonts = {}  # for setting /F1
        self._available_fonts_loaded = None  # for lazy loading fonts
        # each registered name and TTF once, the latest last; for drawing,
        # font lookups, and new wrappers
        self._font_register_events = []
        self._fonts_without_metrics = {}  # resource name to TTF, for read()
        self._font_resources = {}  # registered name and TTF to resource name
        self._embedded_fonts = {}  # fonts the PDF already has, for register_font
        self._key_update_tracker = {}  # new key to old key, for renamed widgets
        self._keys_to_update = []  # for bulk update keys

        # sets attrs from kwargs; a title of None leaves the PDF's, so it
        # isn't assigned, which a signed PDF would reject
        for attr, default in self.USER_PARAMS:
            value = kwargs.get(attr, default)
            if attr != "title" or value is not None:
                setattr(self, attr, value)

        if self.generate_appearance_streams is True:
            self.need_appearances = True

        self._init_helper()

    def __setattr__(self, name: str, value: Any) -> None:
        """
        Sets an attribute, checking the user parameters that are assigned.

        A user parameter other than `title`, such as `need_appearances`, is
        checked by its rule in `USER_PARAM_RULES`, and `title` by its setter.

        Assigning `_stream` discards the cached field graph and output.
        When a new PDF stream replaces the one the template loaded, the
        template's original bytes are let go. `read()` only returns them
        while the stream is the loaded one, so they would never be used
        again. If the operation then fails, `_restore_on_failure` puts back
        both the stream and the original bytes.

        Args:
            name (str): The name of the attribute.
            value (Any): The value of the attribute.

        Raises:
            InvalidInputError: If a user parameter is given a value of the
                wrong type, such as `"no"` for `need_appearances`. It is also
                a `TypeError`.
        """
        if name in self.USER_PARAM_RULES and name != "title":
            value = self.USER_PARAM_RULES[name].check(
                value, f"PdfWrapper option '{name}'"
            )
        super().__setattr__(name, value)

        if name == "_stream":
            self.__dict__.pop("_field_graph", None)
            self.__dict__.pop("_last_output", None)

        original = self.__dict__.get("_original")
        if name == "_stream" and original is not None and value is not original[0]:
            super().__setattr__("_original", None)

    def __getstate__(self) -> dict | tuple[dict, dict]:
        """
        Gets the wrapper state for copying and pickling.

        The graph indexes objects by identity, so each copy must build its
        own graph from the stored PDF.

        Returns:
            dict | tuple[dict, dict]: The instance attributes without the
                cached graph or output, paired with any subclass slot values.
        """
        state = super().__getstate__()
        # Python stores a subclass's slots separately from its instance dictionary.
        attributes = dict(vars(self))
        attributes.pop("_field_graph", None)
        attributes.pop("_last_output", None)
        return (attributes, state[1]) if isinstance(state, tuple) else attributes

    def _check_unsigned(self, action: str) -> None:
        """
        Checks that the PDF can change, since it isn't signed.

        Every operation that changes the PDF calls this first, whatever its
        arguments, since a change would invalidate a signature.

        Args:
            action (str): What the operation does, for the error, such as
                `Cannot fill fields`.

        Raises:
            InvalidOperationError: If the PDF is signed. It is also a
                `ValueError`.
        """
        if self._signed_pdf is not None:
            raise signed_pdf_error(action)

    @cached_property
    def _field_graph(self) -> FieldGraph:
        """
        Discovers fields in the stored PDF without committing queued changes.

        Returns:
            FieldGraph: This wrapper's graph, cached until the next assignment
                to `_stream`.
        """
        return FieldGraph.from_stream(self._stream)

    def _copy(self, pending: bool = False) -> Self:
        """
        Creates an independent copy of this wrapper.

        The copy starts from the current PDF stream, which already contains the title
        and registered font resources, so fonts are not embedded again; their mappings,
        registration events, and the fonts that still need metrics in `read()` are
        copied instead. The recorded PDF version and the version its content
        required are copied so the copy writes the same header when serialized,
        including for features added before copying. Widgets and pending key
        updates are copied so either wrapper can change without affecting the other.
        Readable stream values on widgets are shared because they cannot be duplicated.
        The copy keeps the encryption, and a copy of an encrypted template that
        nothing changed reads as its original bytes too.

        Args:
            pending (bool): Whether queued widget changes stay queued on the copy,
                which starts from the stored stream, so this wrapper doesn't
                change. The copy has the text of each queued script that is a
                readable object, as `_read_queued_scripts` describes. Otherwise
                the changes are committed to this wrapper first, as `read()`
                does. Defaults to False.

        Returns:
            PdfWrapper: The copied `PdfWrapper` object.
        """

        # pylint: disable=W0212
        source = self._stream if pending else self._read()
        result: Self = self.__class__(
            source,
            **{
                each[0]: getattr(self, each[0], each[1])
                for each in self.USER_PARAMS
                if each[0] != "title"
            },
        )
        scripts = self._read_queued_scripts() if pending else []
        result.widgets = deepcopy(
            self.widgets,
            {
                id(value): value
                for widget in self.widgets.values()
                for value in (
                    *vars(widget).values(),
                    *vars(widget)["_committed_values"].values(),
                    *(value for _, value in widget.hooks_to_trigger),
                )
                if readable(value)
            },
        )
        result._install_scripts(scripts)
        result._full_widget_keys = self._full_widget_keys
        result._encryption = self._encryption
        original = self._original
        result._original = (
            (result._stream, original[1])
            if original is not None and source is original[0]
            else None
        )
        result._version = self._version
        result._baseline_version = self._baseline_version
        result._available_fonts = dict(self._available_fonts)
        result._available_fonts_loaded = self._available_fonts_loaded
        result._font_register_events = list(self._font_register_events)
        result._fonts_without_metrics = dict(self._fonts_without_metrics)
        result._font_resources = dict(self._font_resources)
        result._keys_to_update = list(self._keys_to_update)

        return result

    @contextmanager
    def _restore_on_failure(
        self, defer: bool = False, *, for_fill: bool = False
    ) -> Iterator[tuple[list[ClearedSelection], PdfWriter | None]]:
        """
        Restores the wrapper's state if the enclosed operation raises.

        Save the wrapper attributes and stage queued hooks on copies.
        A rejected batch is discarded before the operation starts. Save
        the live widgets after staging so their queues include replayable
        scripts, then adopt the staged updates on those same widgets.
        A later failure restores the saved wrapper and widgets, including
        the pending hooks, before the exception propagates. So does an
        interruption, such as `KeyboardInterrupt`.

        A successful operation keeps its changes for the next call.

        With `defer`, a dropdown whose cleared selection still inherits a
        value can receive a value of its own or be removed. Check after
        the operation and roll it back if the field still inherits a value.

        Args:
            defer (bool): Whether the operation can give a field a value of
                its own or remove it. Defaults to False.
            for_fill (bool): Allow fill to reuse a writer with styles applied.

        Yields:
            tuple[list[ClearedSelection], PdfWriter | None]: The cleared fields
                and the styled writer when fill batches styles with values.
        """

        state = {
            name: value.copy() if isinstance(value, (dict, list)) else value
            for name, value in vars(self).items()
        }
        cleared: list[ClearedSelection] = []
        staged, writer = self._stage_updates(cleared if defer else None, for_fill)
        # A nonseekable script now has a replayable replacement in its queue.
        widget_states = [
            (widget, widget.save_state()) for widget in self.widgets.values()
        ]
        try:
            if staged is not None:
                self._adopt_updates(staged, staged.widgets)
            yield cleared, writer
            check_cleared_selections(self._stream, cleared)
        except BaseException:
            # also an interruption, such as by Ctrl+C, so a caller that
            # handles it keeps the wrapper as it was
            self.__dict__.clear()
            self.__dict__.update(state)
            for widget, widget_state in widget_states:
                widget.restore_state(widget_state)
            raise

    @contextmanager
    def _staged_output(self) -> Iterator[bytes]:
        """
        The staged read commits on success and needs no cleanup on failure.

        A signed PDF has nothing to stage, and its bytes are output as they are.
        """
        if self._signed_pdf is not None:
            yield self._signed_pdf
            return
        with self._staged_read() as source:  # pylint: disable=W0135
            yield from source._reusable_output()  # noqa: SLF001 # pylint: disable=W0212

    @contextmanager
    def _staged_read(self) -> Iterator[Self]:
        """Adopt queued edits only after the caller finishes reading successfully."""
        staged, _ = self._stage_updates()
        if staged is None:
            yield self
            return

        # pylint: disable=W0212
        pending = {key: self.widgets[key] for key in staged.widgets}
        # A read override or the destination can edit the wrapper before
        # write finishes. Never replace those edits with an older revision.
        base = self._stream
        states = {key: widget.save_state() for key, widget in pending.items()}
        # A subclass can inspect other fields while reading page settings.
        staged.widgets = {**self.widgets, **staged.widgets}
        yield staged

        if self._stream is not base or any(
            self.widgets.get(key) is not widget or vars(widget) != states[key]
            for key, widget in pending.items()
        ):
            return

        self._adopt_updates(staged, pending)
        self._last_output = staged._last_output  # noqa: SLF001

    def _output_settings(self) -> tuple:
        """Return the inputs to output processing other than the stored PDF."""
        return (
            self._version,
            self._baseline_version,
            self.need_appearances,
            self.generate_appearance_streams,
            tuple(self._fonts_without_metrics.items()),
        )

    def _reusable_output(self) -> Iterator[bytes]:
        """
        Reuse this wrapper's last unencrypted output for the current stream.

        Assigning the stream drops the result. Check the settings separately
        since they can change without replacing the stream. A destination
        can edit the wrapper or clear caches before accepting the bytes.
        """
        if self._encryption is not None:
            yield self._output()
            return

        stream = self._stream
        settings = self._output_settings()
        generation = cache.output_generation()
        previous = self._last_output
        if previous is not None and previous.settings == settings:
            content = previous.content
            if content is not None:
                yield content
                return

        content = self._output()
        yield content
        if self._stream is stream and self._output_settings() == settings:
            self._last_output = cache.remember_output(generation, settings, content)

    def _output(self) -> bytes:
        """Applies final output processing to the current stored stream."""
        stream = self._stream
        original = self._original
        unchanged = original is not None and stream is original[0]
        result = self._egress(stream, self._encryption, unchanged)
        version = self._choose_version(result, self._recorded_version())
        if original is not None and unchanged and result is stream:
            result = original[1]
        if version:
            result = set_version(result, get_version(result), version)
        return result

    def _egress(
        self, stream: bytes, encryption: bytes | None = None, unchanged: bool = False
    ) -> bytes:
        """
        Applies the egress steps of `read()` to a PDF stream, except its version.

        These are the appearance handling for `need_appearances`, the update
        of the AcroForm `/Fields` array, and the repair of widget appearances
        that aren't valid. The fields are also listed before
        appearance streams are generated, since the generator draws only the
        fields that the AcroForm lists, such as created fields. With
        `encryption`, the last write also encrypts the PDF. The wrapper is
        not changed.

        Args:
            stream (bytes): The PDF stream, such as the wrapper's stored stream.
            encryption (bytes | None): The encryption to write the output
                with, from `get_encryption`, or None to write it without
                encryption, as `version` and `change_version` need. Defaults
                to None.
            unchanged (bool): Whether `stream` is an encrypted template that
                nothing changed. If no step changes it, it is then returned
                as it is, without encryption, so that `read()` can return the
                original bytes. Defaults to False.

        Returns:
            bytes: The processed PDF stream, with the header of the last PDF
                writer that rewrote it.
        """

        result = stream
        if self.need_appearances and result:
            if self._fonts_without_metrics:
                result = add_font_metrics(
                    result, tuple(self._fonts_without_metrics.items())
                )
            if self._generates_appearances:
                result = sync_acroform_fields(result)
            result = appearance_streams_handler(
                result, self.generate_appearance_streams
            )

        if not result:
            return result

        # only while no step before it changed the stream
        keep = unchanged and result is stream
        return sync_acroform_fields(result, encryption, keep)

    def _choose_version(self, output: bytes, version: str | None) -> str | None:
        """
        Chooses the PDF version to write into the header of an egress output.

        The version is raised only when the output requires a newer one than the
        recorded version, the baseline, and a catalog `/Version` override.

        Args:
            output (bytes): The output of `_egress`.
            version (str | None): The recorded PDF version.

        Returns:
            str | None: `version`, raised for the newer features that operations
                added, or None for an empty output.
        """

        if not output:
            return None

        if can_need_newer_version(version):
            return get_output_version(
                version,
                # a catalog /Version override also covers the output's features
                get_newest_version(
                    [self._baseline_version, get_catalog_version(output)]
                ),
                get_required_version(output),
            )

        return version

    def _with_pending_feature_changes(self, stream: bytes) -> bytes:
        """
        Applies the queued widget changes that can add or remove a table feature.

        These are the hooks in `FEATURE_HOOKS`, such as comb, tooltips, and
        widget JavaScript, applied in queue order to a copy of `stream`, so the
        result has the features that `read()` would write. Other changes can't
        change the version, and are left out, so a hook that would fail, such as
        a font size on a field without a valid `/DA`, doesn't raise here. They are
        queued on shallow copies of the widgets, so they reach the annotations
        that `read()` changes, and the widgets and their queues are not
        changed. Every JavaScript value is applied as
        an empty script, since only whether a script is written matters, so a
        path or a readable object is left for `read()` to open or read. If a
        change still can't be applied, such as removing a tooltip that a shared
        parent field sets, `stream` is returned unchanged, so the version is the
        committed document's, and `read()` raises the error.

        Args:
            stream (bytes): The PDF stream, such as the wrapper's stored stream.

        Returns:
            bytes: The stream with those changes applied, or `stream` when none
                are queued or they can't be applied.
        """

        pending = {}
        for key, widget in self.widgets.items():
            hooks = [
                (hook, "" if hook in _JAVASCRIPT_HOOKS else value)
                for hook, value in widget.hooks_to_trigger
                if hook in FEATURE_HOOKS
            ]
            if hooks:
                # a copy of the widget's type, so the hooks reach the
                # annotations they reach in read()
                pending[key] = copy(widget)
                vars(pending[key])["hooks_to_trigger"] = hooks
        if not pending:
            return stream

        try:
            return trigger_widget_hooks(stream, pending, self.use_full_widget_name)
        # any error a hook raises is left for read(), which reverts the queue
        except Exception:  # noqa: BLE001 # pylint: disable=W0718
            return stream


def check_unsigned(pdf: WrapperCore, action: str) -> None:
    """
    Checks that a wrapper's PDF can change, for a change made outside it.

    A CLI command that can apply no change at all, such as `update field`
    with no updates, calls this first, since it would otherwise write the
    signed PDF as a result.

    Args:
        pdf (WrapperCore): The wrapper.
        action (str): What the command does, for the error, such as
            `Cannot update fields`.

    Raises:
        InvalidOperationError: If the PDF is signed. It is also a
            `ValueError`.
    """
    pdf._check_unsigned(action)  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001 # pylint: disable=W0212
