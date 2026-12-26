# Public operations stay with their shared state and rollback logic.
# pylint: disable=too-many-lines
"""
A module for wrapping PDF form operations, providing a high-level interface
for filling, creating, and manipulating PDF forms.

This module simplifies common tasks such as:
- Filling PDF forms with data from a dictionary.
- Creating new form fields (widgets) on a PDF.
- Drawing text and images onto a PDF.
- Registering custom fonts for use in form fields.
- Merging multiple PDF forms.

The core class, `PdfWrapper`, encapsulates a PDF document and provides
methods for interacting with its form fields and content. It leverages
lower-level modules within the `PyPDFForm` library to handle the
underlying PDF manipulation. `PdfArray` is a list of `PdfWrapper` objects
that merges them when sliced or merged.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager, nullcontext
from contextvars import ContextVar
from copy import copy, deepcopy
from dataclasses import asdict
from functools import cached_property
from io import StringIO
from os import PathLike
from threading import Lock
from typing import (
    TYPE_CHECKING,
    Any,
    BinaryIO,
    NamedTuple,
    TextIO,
    TypedDict,
    Unpack,
    cast,
    get_args,
)

from ..appearance.streams import appearance_streams_handler
from ..backends.pypdf.adapter import field_writer
from ..backends.reportlab.fonts import temporary_font_registration, validate_font
from ..core.cache import CachedOutput, cache
from ..core.constants import (
    CHOICES_HOOK,
    DEFAULT_APPEARANCE_HOOKS,
    FONT_HOOK,
    PDF_VERSIONS,
    ScriptHook,
)
from ..core.deprecation import reject_unsupported_kwargs
from ..core.errors import (
    InvalidInputError,
    InvalidInputTypeError,
    InvalidInputValueError,
    InvalidOperationNotImplementedError,
    InvalidOperationValueError,
    OutputError,
    OutputOSError,
    UnsupportedFeatureValueError,
    field_label,
    translating,
)
from ..core.inputs import (
    Readable,
    fp_or_f_obj_or_f_content_to_content,
    fp_or_f_obj_or_stream_to_stream,
    get_position,
    readable,
    set_position,
)
from ..core.rules.arguments import check_placements
from ..core.rules.properties import (
    BinarySource,
    Boolean,
    FieldName,
    Integer,
    Number,
    OneOf,
    Script,
    String,
)
from ..core.rules.sequences import Color
from ..model.annotations import AnnotationTypes
from ..model.fields import (
    CheckBoxField,
    DropdownField,
    FieldTypes,
    ImageField,
    RadioGroup,
    SignatureField,
)
from ..model.raw import RawText, RawTypes
from ..model.widgets.base import FontChange
from ..model.widgets.dropdown import Dropdown
from ..model.widgets.image import Image
from ..model.widgets.radio import Radio
from ..model.widgets.text import Text
from ..operations.acro_js import get_on_open_javascript, set_on_open_javascript
from ..operations.annotation import create_annotations
from ..operations.coordinate import check_coordinate_grid, generate_coordinate_grid
from ..operations.draw import (
    copy_watermark_widgets,
    create_watermarks_and_draw,
    merge_watermarks_with_pdf,
)
from ..operations.fill import ImageReads, fill
from ..operations.font import (
    add_font_metrics,
    get_all_available_fonts,
    get_font_resource_names,
    register_font_acroform,
)
from ..operations.inspect import (
    build_widgets,
    count_widget_occurrences,
    get_key_types,
    get_widget_positions,
)
from ..operations.merge import rename_collisions
from ..operations.output import sync_acroform_fields, write_path
from ..operations.pages import PageSplitter
from ..operations.prepare.lookup import get_builder
from ..operations.remove import remove_widgets_by_keys
from ..operations.rename import KeyUpdate, update_widget_keys
from ..operations.style.hooks import (
    ClearedSelection,
    apply_widget_hooks,
    check_cleared_selections,
    trigger_widget_hooks,
)
from ..operations.style.title import get_title, read_title, set_title
from ..pdf.copying.documents import merge_pdfs
from ..pdf.copying.pruning import ParentCycleError
from ..pdf.fields.graph import FieldGraph
from ..pdf.fields.keys import get_widget_key
from ..pdf.fields.values import is_unchanged, record_pdf_value
from ..pdf.form_fonts import PageFonts, load_form
from ..pdf.objects import get_page_count
from ..pdf.versions import (
    can_need_newer_version,
    get_catalog_version,
    get_kept_versions,
    get_newest_version,
    get_older_version,
    get_output_version,
    get_required_version,
    get_version,
    set_version,
)

if TYPE_CHECKING:
    from pypdf import PdfWriter

    from ..operations.blank import BlankPage


_FULL_NAME_RENAME_MESSAGE = (
    "Renaming form fields is not supported when use_full_widget_name is True."
)

_JAVASCRIPT_HOOKS = frozenset(get_args(ScriptHook))
# widget property hooks that can add or remove a feature above: comb (1.5),
# tooltips (/TU), and JavaScript actions; PdfWrapper.version applies them to
# a copy of the PDF while they are queued
FEATURE_HOOKS = (
    frozenset({"update_text_field_comb", "update_field_tooltip"}) | _JAVASCRIPT_HOOKS
)


_PENDING_WRITE: ContextVar[tuple[PdfWrapper, ExitStack] | None] = ContextVar(
    "_PENDING_WRITE", default=None
)


RENAME_ARGUMENT_RULES = {"new_key": FieldName(), "index": Integer(minimum=0)}
"""The rules of `update_widget_key`'s new key and index, which the CLI's rename schema uses."""


class _WrapperArguments(TypedDict, total=False):
    """Optional settings accepted when opening a form."""

    use_full_widget_name: bool
    need_appearances: bool
    generate_appearance_streams: bool
    title: str | None


_FillValue = str | bool | int | float | PathLike | Readable[bytes] | bytes | None


class _FillArguments(TypedDict, total=False):
    """Optional settings accepted when filling a form."""

    readonly: bool


# The document, font registrations and queued changes stay together for rollback.
class PdfWrapper:  # pylint: disable=too-many-instance-attributes
    """
    A class to wrap PDF form operations, providing a simplified interface
    for common tasks such as filling, creating, and manipulating PDF forms.

    The `PdfWrapper` class encapsulates a PDF document and provides methods
    for interacting with its form fields (widgets) and content. It leverages
    lower-level modules within the `PyPDFForm` library to handle the
    underlying PDF manipulation.

    Attributes:
        USER_PARAMS (list): A list of user-configurable parameters and their default values.
            These parameters can be set during initialization using keyword arguments.
            Current parameters include:
                - `use_full_widget_name` (bool): Whether to use the full widget name when
                  filling the form.
                - `need_appearances` (bool): Whether to set the `NeedAppearances` flag in the
                  PDF's AcroForm dictionary.
                - `generate_appearance_streams` (bool): Whether to generate appearance streams
                  with pikepdf for the text fields and dropdowns that need one, such as the ones
                  filled, except for those it can't draw, which PDF viewers draw instead. Other
                  fields keep their appearance streams.
                - `title` (str | None): The title stored in the PDF's document
                  metadata. A non-None value replaces the existing title; None
                  preserves it.
        USER_PARAM_RULES (dict): The rule that checks each user parameter,
            when the wrapper is created and when it is assigned later.

    """

    use_full_widget_name: bool
    need_appearances: bool
    generate_appearance_streams: bool
    _last_output: CachedOutput | None = None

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
        **kwargs: Unpack[_WrapperArguments],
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
                the wrong type, such as `need_appearances="no"`, or the template type is
                unsupported, which is also a `TypeError`. If the template path cannot be opened,
                it is also the `OSError` that opening it raised, such as `FileNotFoundError`,
                which is its cause.
            UnsupportedFeatureError: If the PDF reader reports damage or requires a password to open
                the template. You can catch the original exception type, such as pypdf's
                `PdfStreamError` for a truncated PDF. The original exception is the cause.
                If a field has invalid flags (`/Ff`), the error names the field and is also
                a `ValueError`.
        """

        super().__init__()
        reject_unsupported_kwargs(
            self, "__init__", kwargs, [each[0] for each in self.USER_PARAMS]
        )
        with translating(InvalidInputError, "PdfWrapper argument 'template'"):
            template_stream = fp_or_f_obj_or_stream_to_stream(template)
        self._stream, self._encryption, original = load_form(template_stream)
        # the stream as loaded and the original encrypted bytes; while the
        # stream is still this one, read() returns the original bytes, which
        # a signature can cover. Not when loading changed the PDF, such as by
        # renaming its fonts. A new stream lets them go, as __setattr__ says
        self._original = (self._stream, original) if original is not None else None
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

        # sets attrs from kwargs
        for attr, default in self.USER_PARAMS:
            setattr(self, attr, kwargs.get(attr, default))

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

    @cached_property
    def _field_graph(self) -> FieldGraph:
        """
        Discovers fields in the stored PDF without committing queued changes.

        Returns:
            FieldGraph: This wrapper's graph, cached until the next assignment
                to `_stream`.
        """
        return FieldGraph.from_stream(self._stream)

    def _from_merged(
        self,
        stream: bytes,
        fonts_without_metrics: dict[str, bytes],
        encryption: bytes | None,
        inputs: Sequence[PdfWrapper],
        streams: Sequence[bytes],
    ) -> PdfWrapper:
        """
        Creates a wrapper of a merged PDF whose content starts with this wrapper's.

        The new wrapper uses this wrapper's user parameters and inherits its
        registered custom fonts, as `_register_fonts` describes. Its PDF
        version comes from `_set_merged_versions`.

        Args:
            stream (bytes): The merged PDF.
            fonts_without_metrics (dict[str, bytes]): The TTF stream of each
                font of the merged PDF that still needs metrics in `read()`, by
                its resource name.
            encryption (bytes | None): The encryption that `read()` encrypts
                the merged PDF with, as `get_encryption` gives it, or None.
            inputs (Sequence[PdfWrapper]): The merged wrappers that aren't
                empty, starting with this one or a copy of it.
            streams (Sequence[bytes]): The PDF of each input, as `_read()`
                gives it.

        Returns:
            PdfWrapper: The new wrapper.
        """

        # Reading the title must apply edits only to the merge copy.
        result = self.__class__(
            # pypdf writes its default header, %PDF-1.3
            set_version(
                stream,
                get_version(stream),
                get_newest_version(
                    [each._recorded_version() for each in inputs]  # noqa: SLF001 # pylint: disable=W0212
                ),
            ),
            **{
                name: getattr(inputs[0], name, default)
                for name, default in self.USER_PARAMS
            },
        )
        result._encryption = encryption  # noqa: SLF001 # pylint: disable=W0212

        self._register_fonts(
            result,
            self._font_resources,
            self._font_register_events,
            fonts_without_metrics,
        )
        result._set_merged_versions(inputs, streams)  # noqa: SLF001 # pylint: disable=W0212

        return result

    def _set_merged_versions(
        self, inputs: Sequence[PdfWrapper], streams: Sequence[bytes]
    ) -> None:
        """
        Sets the PDF version and baseline of this wrapper of a merged PDF.

        Only what the merged PDF contains counts. Usually, the version is the
        newest one the inputs recorded, which the header already has. The
        baseline is the newest version the inputs' own content needed, so
        `read()` still raises the version for features added later.

        That doesn't work when an input's header is older than its own
        content needs, such as after `change_version`. Its baseline would hide
        features added to the other inputs. Then each input gets its own
        version, the way its own `read()` would find it, but only for what
        this wrapper's `read()` keeps of it:

        - `read()`'s final steps run first, with this wrapper's settings,
          which are the first input's. So an appearance they remove doesn't
          count.
        - `get_kept_versions` then scans what is kept of each input.
        - Each input's baseline covers only what is kept of it, so content
          that the merge drops doesn't hide later features.

        This reads every input again, so it only runs in this case.

        Args:
            inputs (Sequence[PdfWrapper]): The merged wrappers that aren't
                empty.
            streams (Sequence[bytes]): The PDF of each input, as `_read()`
                gives it.
        """

        # pylint: disable=W0212
        recorded = [each._recorded_version() for each in inputs]  # noqa: SLF001
        version = get_newest_version(recorded)
        baseline = get_newest_version(
            [each._baseline_version for each in inputs]  # noqa: SLF001
        )
        if (
            can_need_newer_version(version)
            and get_newest_version([version, baseline]) != version
        ):
            kept_versions = get_kept_versions(
                self._egress(self._stream),
                streams,
                self.need_appearances,
            )
            versions = []
            baselines = []
            for each, stream, each_version, kept in zip(
                inputs, streams, recorded, kept_versions, strict=True
            ):
                own_baseline = each._baseline_version  # noqa: SLF001
                covered = get_newest_version(
                    [own_baseline, get_catalog_version(stream)]
                )
                versions.append(get_output_version(each_version, covered, kept))
                baselines.append(get_older_version(kept, own_baseline))
            version = get_newest_version(versions)
            baseline = get_newest_version(baselines)
            self._stream = set_version(self._stream, get_version(self._stream), version)
            self._version = version

        if can_need_newer_version(version):
            self._baseline_version = baseline

    @staticmethod
    def _register_fonts(
        other: PdfWrapper,
        font_resources: dict[tuple[str, bytes], str],
        font_register_events: list[tuple[str, bytes]],
        fonts_without_metrics: dict[str, bytes],
    ) -> None:
        """
        Registers custom fonts on a wrapper created from another one.

        The new wrapper's PDF already has the fonts under the same resource
        names, so they are registered without embedding them again. The fonts
        are passed in, rather than read from the other wrapper, so a page can
        be built after the wrapper it comes from has changed.

        Args:
            other (PdfWrapper): The new wrapper, of a page or a merged PDF.
            font_resources (dict[tuple[str, bytes], str]): The resource name
                of each registered font, by its name and TTF stream.
            font_register_events (list[tuple[str, bytes]]): The name and TTF
                stream of each distinct registration, ordered by when each was
                last registered.
            fonts_without_metrics (dict[str, bytes]): The TTF stream of each
                font of its PDF that still needs metrics in `read()`, by its
                resource name.
        """

        # pylint: disable=W0212
        other._embedded_fonts = font_resources
        for event in font_register_events:
            other.register_font(event[0], event[1])
        other._embedded_fonts = {}
        other._fonts_without_metrics.update(fonts_without_metrics)

    def _copy(self, pending: bool = False) -> PdfWrapper:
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
        result: PdfWrapper = self.__class__(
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
        the pending hooks, before the exception propagates.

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
        except Exception:
            self.__dict__.clear()
            self.__dict__.update(state)
            for widget, widget_state in widget_states:
                widget.restore_state(widget_state)
            raise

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

    @property
    def title(self) -> str | None:
        """
        Gets the title stored in the PDF's document metadata.

        The title is read lazily from the current PDF stream.

        Returns:
            str | None: The current document title, or None when no title exists.
        """

        with self._staged_read() as source:
            return get_title(source._stream)  # noqa: SLF001 # pylint: disable=W0212

    @title.setter
    def title(self, value: str | None) -> None:
        """
        Updates the title stored in the PDF's document metadata.

        A non-None value is written to the underlying PDF stream immediately.
        None is ignored so the current title is preserved.

        Args:
            value (str | None): The new document title, or None to preserve the
                current title.

        Raises:
            InvalidInputError: If the title isn't a string or None. It is also
                a `TypeError`.
        """

        if value is not None:
            self.USER_PARAM_RULES["title"].check(value, "PdfWrapper option 'title'")
            with self._restore_on_failure():
                self._stream = set_title(self._stream, value)

    @property
    def schema(self) -> dict:
        """
        Returns the JSON schema of the PDF form, describing the structure and data types of the
        form fields.

        This schema can be used to generate user interfaces or validate data before filling the
        form.

        Returns:
            dict: A dictionary representing the JSON schema of the PDF form.
        """

        return {
            "type": "object",
            "properties": {
                key: value.schema_definition for key, value in self.widgets.items()
            },
            "additionalProperties": False,
        }

    @property
    def data(self) -> dict:
        """
        Returns a dictionary of the current data in the PDF form fields.

        The keys of the dictionary are the form field names, and the values are
        the current values of those fields. This property provides a convenient
        way to extract all filled data from the PDF.

        Returns:
            dict: A dictionary where keys are form field names (str) and values are
                  their corresponding data (str | bool | int | None).
        """

        return {key: value.value for key, value in self.widgets.items()}

    @property
    def sample_data(self) -> dict:
        """
        Returns sample data for the PDF form, providing example values for each form field.

        This sample data can be used for testing or demonstration purposes.
        Fields without a usable sample value, including empty dropdowns and
        radio groups, are omitted so the sample remains valid against the schema.

        Returns:
            dict: A dictionary containing sample data for the PDF form.
        """

        return {
            key: sample
            for key, widget in self.widgets.items()
            if (sample := widget.sample_value) is not None
        }

    @property
    def version(self) -> str | None:
        """
        Returns the PDF version of the underlying PDF document.

        This is the version in the header of `read()` output. It is read from the
        template's header when the wrapper is created, or set by `change_version`,
        and raised when an operation adds a feature that requires a newer version,
        such as a form field added to a PDF 1.1 document. A header that already
        understates the template's own content is kept. When the template has no
        supported header, the version is read from the current PDF stream instead.
        Pending widget changes are not applied to the wrapper, but those that can
        change the version, such as comb, tooltips, and widget JavaScript, are
        applied to a copy of the PDF, so the result matches the next `read()`.
        When they can't be applied, the committed document's version is returned,
        and `read()` raises the error.

        Returns:
            str | None: The PDF version as a string, or None if the version cannot be determined.
        """

        version = self._recorded_version()
        if not can_need_newer_version(version):
            return version

        return self._choose_version(
            self._egress(self._with_pending_feature_changes(self._stream)), version
        )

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

    @property
    def fonts(self) -> list:
        """
        Returns a list of the names of the currently registered fonts.

        Accessing this property loads AcroForm fonts from the PDF stream if
        they have not already been loaded.

        Returns:
            list: A list of font names (str).
        """

        return list(self._ensure_available_fonts_loaded().keys())

    @property
    def pages(self) -> Sequence[PdfWrapper]:
        """
        Returns a list of `PdfWrapper` objects, each representing a single page in the PDF document.

        This allows you to work with individual pages of the PDF. Each page wrapper
        preserves the page's original widgets and inherits the current wrapper's user
        parameters and PDF version, which is raised for the newer features that
        operations added to the page. A catalog `/Version` override, which the page
        doesn't keep, counts toward that version. Content of other pages is not
        copied: links and GoTo actions to other pages are removed, and a field
        shared with other pages keeps only its widgets on the page. A link or
        GoTo action that goes to a named destination on the page goes straight
        to the place, since the page doesn't keep the names. A page keeps
        the fonts that its fields use and the registered fonts, which are
        registered again on its wrapper, and is encrypted the way this wrapper
        is. It also keeps the catalog's `/Extensions`, which lists what the PDF
        needs beyond its version, such as AES-256 encryption.

        The PDF is read once, when the list is returned, and each page is built
        the first time it is taken from the list or used, so taking one page
        doesn't build the others. Until a page is first used, its type is a
        private subclass of `PdfWrapper`, so `isinstance` already works, and
        it becomes a `PdfWrapper` once built. For a subclass of `PdfWrapper`,
        every page is built when the list is returned instead, so each page
        is of that subclass from the start. The list keeps the PDF and the settings of this
        wrapper as they are now, so later changes to this wrapper don't change
        its pages. Get the list again to see them.

        Returns:
            Sequence[PdfWrapper]: A `PdfArray` with one `PdfWrapper` for each
                page in the PDF.

        Raises:
            UnsupportedFeatureError: If a page refers to content of another
                page in another way, such as an action that resets a field on
                another page, or a field shared with another page has a
                `/Parent` cycle before an entry it inherits. For `PdfWrapper`
                itself, it is raised when that page is taken from the list or
                first used. For a subclass, it is raised when `.pages` is
                accessed, since every page is built then. The error names such
                a field by its full name when `widgets` is keyed by full names.
                It is also a `ValueError`.
        """

        with self._staged_read() as source:
            return source._build_pages()  # noqa: SLF001 # pylint: disable=W0212

    def _build_pages(self) -> Sequence[PdfWrapper]:
        """Build the page list from the current stream and settings."""
        stream = self._stream
        registered = frozenset(self._font_resources.values())
        # the full name is found only for an error, so the pages are the same
        splitter = PageSplitter(
            stream, lambda field: get_widget_key(field, True), PageFonts(registered)
        )
        version = self._recorded_version()
        # pages don't keep the catalog, so a /Version override moves to the header
        version = get_newest_version([version, splitter.catalog_version]) or version

        # pages are built later, from this wrapper as it is now
        page_class = self.__class__
        # the title comes from the same read, unless a subclass changes how
        # it is read
        own_title = page_class.title is PdfWrapper.title
        params = cast(
            "_WrapperArguments",
            {
                param: (
                    read_title(splitter.reader)
                    if param == "title" and own_title
                    else getattr(self, param)
                )
                for param, _ in self.USER_PARAMS
            },
        )
        full_widget_keys = self._full_widget_keys
        baseline_version = self._baseline_version
        encryption = self._encryption
        fonts_without_metrics = dict(self._fonts_without_metrics)
        font_resources = dict(self._font_resources)
        font_register_events = list(self._font_register_events)

        def build(index: int) -> PdfWrapper:
            # Only the source, registered resources and index identify a
            # page. The splitter belongs to this list and isn't cached.
            key = (PageSplitter, stream, registered)
            with _PAGE_LOCKS[hash(stream) % len(_PAGE_LOCKS)]:
                try:
                    each = cache.get_page(
                        key, index, lambda: splitter.get_page_stream(index)
                    )
                except ParentCycleError as error:
                    if full_widget_keys and error.full_name_message is not None:
                        error.args = (error.full_name_message,)
                    raise
            # the stored stream's header may be a PDF writer's default
            page = page_class(set_version(each, get_version(each), version), **params)
            # so features that operations added still raise the page's version
            page._baseline_version = baseline_version  # noqa: SLF001 # pylint: disable=W0212
            page._encryption = encryption  # noqa: SLF001 # pylint: disable=W0212

            # a merged PDF can have fonts that the page doesn't keep
            kept = (
                get_font_resource_names(page._stream)  # noqa: SLF001 # pylint: disable=W0212
                if fonts_without_metrics
                else ()
            )
            page_class._register_fonts(  # noqa: SLF001 # pylint: disable=W0212
                page,
                font_resources,
                font_register_events,
                {
                    name: ttf_stream
                    for name, ttf_stream in fonts_without_metrics.items()
                    if name in kept
                },
            )
            return page

        if page_class is not PdfWrapper:
            # an unbuilt page is a subclass of PdfWrapper, not of this class,
            # so these pages are built now
            return PdfArray(build(index) for index in range(splitter.page_count))
        lock = Lock()
        result = []
        for index in range(splitter.page_count):
            page = object.__new__(_UnbuiltPage)
            pending = _PendingPage(build, index, lock)
            object.__getattribute__(page, "__dict__")[_PAGE_STATE] = pending
            result.append(page)
        return PdfArray(result)

    @property
    def on_open_javascript(self) -> str | None:
        """
        Gets the JavaScript stored in the PDF's document-open action.

        The script is read lazily from the current PDF stream, including an existing
        JavaScript `/OpenAction` in the input template.

        Returns:
            str | None: The document-open script, or None if absent or unreadable.
        """

        with self._staged_read() as source:
            return get_on_open_javascript(source._stream)  # noqa: SLF001 # pylint: disable=W0212

    @on_open_javascript.setter
    def on_open_javascript(self, value: str | TextIO) -> None:
        """
        Sets the JavaScript script that executes when the PDF is opened.

        Assignment immediately writes a JavaScript `/OpenAction` to the stored
        PDF stream, replacing any existing document-open action.

        Args:
            value (str | TextIO): The JavaScript script, provided as either:
                - str: The JavaScript code as a string, or a file path to a .js file.
                - TextIO: An open file-like object containing the JavaScript code.

        Raises:
            InvalidInputError: If the value is neither a string nor a readable object,
                such as None, which is also a `TypeError`. If the script file can't be
                read, it is also the `OSError` that reading it raised, which is its cause.
        """

        subject = "PdfWrapper property 'on_open_javascript'"
        Script().check(value, subject)
        with translating(InvalidInputError, subject):
            script = fp_or_f_obj_or_f_content_to_content(value)
        with self._restore_on_failure():
            self._stream = set_on_open_javascript(self._stream, script)

    def read(self) -> bytes:
        """
        Reads the PDF document and returns its content as bytes.

        This method retrieves the PDF stream and performs several processing steps:
        1. Stages widget hooks and font changes. If a
           hook raises, all queued widget updates are reverted before the error
           propagates. If output fails later, the changes stay queued for retry.
        2. If `need_appearances` is enabled, it handles appearance streams and the
           `/NeedAppearances` flag, which may include removing XFA and explicitly
           generating appearance streams. Fonts registered while it was disabled
           first get the font metrics that appearance generation uses, and
           appearance streams are generated after step 3, since the generator
           draws only the fields that the AcroForm lists.
        3. Adds the fields of page widget annotations to the AcroForm `/Fields`
           array, keeping every field already listed, including fields without
           a widget on a page, and makes page widget appearances valid, such as
           by removing the value strings earlier versions wrote. The stream is
           left unchanged when no page has a widget annotation, unless it is
           encrypted in this step.
           An encrypted template that nothing changed, such as one without
           fields, is returned with its original bytes instead, since a
           signature can cover them.
        4. Encrypts the output the way the template was encrypted, in the same
           write as step 3, as `use_encryption` describes. It keeps the
           template's cipher, owner password, and permissions, such as not
           allowing printing. A merged PDF is encrypted the way its first
           encrypted input was. With AES, the bytes of the output differ from
           one read to the next, but its content doesn't.
        5. Writes the wrapper's PDF version into the header after egress
           processing, since PDF writers may emit their own default version.
           The version read from the template or set by `change_version` is
           raised when the output has a newer feature than both it and the
           content it was read or set for, such as an interactive form added to
           a PDF 1.1 document.
        The wrapper's stored stream is not replaced by these final egress-only changes.

        Returns:
            bytes: The processed PDF document content as a byte string.

        Raises:
            PyPDFFormError: If a queued change can't be applied, such as a font
                that isn't registered (`InvalidInputError`), a field without a
                default appearance (`UnsupportedFeatureError`), or a property
                that a parent field shared with other fields sets
                (`InvalidOperationError`). The error names the field and is
                also a `ValueError`.
        """

        pending = _PENDING_WRITE.get()
        if pending is not None and pending[0] is self:
            return pending[1].enter_context(self._staged_output())
        with self._staged_output() as content:
            return content

    @contextmanager
    def _read_for_write(self) -> Iterator[bytes]:
        """
        Calls the public read method, including any subclass override.

        Keep this wrapper's staged output open until the destination accepts
        the bytes. Restore the previous context before calling the destination
        so reads it initiates are independent of this write.
        """
        with ExitStack() as stack:
            token = _PENDING_WRITE.set((self, stack))
            try:
                content = self.read()
            finally:
                _PENDING_WRITE.reset(token)
            yield content

    def _stage_updates(
        self, cleared: list[ClearedSelection] | None = None, for_fill: bool = False
    ) -> tuple[PdfWrapper | None, PdfWriter | None]:
        """Apply queued properties to copies, discarding a rejected batch."""
        pending = {
            key: widget
            for key, widget in self.widgets.items()
            if widget.hooks_to_trigger
        }
        if not pending:
            return None, None
        # pylint: disable=W0212
        staged: PdfWrapper = copy(self)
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

    def _adopt_updates(self, staged: PdfWrapper, keys: Collection[str | None]) -> None:
        """Publish the applied hooks on the original widget objects."""
        # pylint: disable=W0212
        if staged._stream is not self._stream:
            self._stream = staged._stream
        self._available_fonts = staged._available_fonts
        self._available_fonts_loaded = staged._available_fonts_loaded
        for key in keys:
            self.widgets[key].restore_state(vars(staged.widgets[key]))

    @contextmanager
    def _staged_output(self) -> Iterator[bytes]:
        """The staged read commits on success and needs no cleanup on failure."""
        with self._staged_read() as source:  # pylint: disable=W0135
            yield from source._reusable_output()  # noqa: SLF001 # pylint: disable=W0212

    @contextmanager
    def _staged_read(self) -> Iterator[PdfWrapper]:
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

    def write(self, dest: str | bytes | PathLike | BinaryIO) -> PdfWrapper:
        """
        Call `read()`, then write its result to a path or an open binary stream.

        Paths use atomic replacement after a sibling temporary file closes; failures preserve
        existing bytes. Symlinks are followed and permission bits preserved; new files are
        private (0600 on POSIX). Other metadata and hard links are not preserved. Stream write
        failures can leave partial output. Streams may return None when they do not report a
        byte count.
        If output fails after applying the hooks, the edits stay queued for retry.

        Args:
            dest (str | bytes | PathLike | BinaryIO): A regular file path or writable binary stream.

        Returns:
            PdfWrapper: The `PdfWrapper` object, allowing for method chaining.

        Raises:
            InvalidInputError: If `dest` is neither a path nor an object with a `write` method. It
                is also a `TypeError`.
            PyPDFFormError: If a queued change can't be applied, as `read()` describes.
            OutputError: If the path isn't a regular file, the temporary file or stream was written
                incompletely, or writing raised an `OSError`, such as `PermissionError`. It is also
                an `OSError`, the one writing raised, which is its cause.
        """

        is_path = isinstance(dest, (str, bytes, PathLike))
        if not is_path and not callable(getattr(dest, "write", None)):
            msg = (
                "write argument 'dest' must be a file path or a writable binary "
                f"stream, not {type(dest).__name__}."
            )
            raise InvalidInputTypeError(msg)

        with (
            self._read_for_write() as content,
            translating(OutputError, "Cannot write the PDF"),
        ):
            if is_path:
                write_path(dest, content)
            else:
                written = dest.write(content)
                if written is not None and written != len(content):
                    message = "The PDF stream write was incomplete."
                    raise OutputOSError(message)

        return self

    def change_version(self, version: str) -> PdfWrapper:
        """
        Changes the PDF version of the underlying document.

        The method replaces the PDF header version marker of the current stream, which
        an earlier operation's PDF writer may have set to its own default, and updates
        the version that `read()` writes into its output. The version is kept for the
        content the document has now, including what `read()` adds for the wrapper's
        current options, such as an AcroForm for `need_appearances`, even if that
        content requires a newer version. Later operations, and options enabled
        later, that add a newer feature raise it again. It does not
        otherwise validate or rewrite the document for version-specific compatibility.

        Args:
            version (str): The new PDF version string (e.g., "1.7"), one of 1.0 to 1.7 and 2.0.

        Returns:
            PdfWrapper: The `PdfWrapper` object, allowing for method chaining.

        Raises:
            InvalidInputError: If the version isn't a string, which is also a `TypeError`, or isn't
                one of those versions, such as "9.9", which is also a `ValueError`.
        """

        OneOf(*PDF_VERSIONS).check(version, "change_version argument 'version'")
        with self._restore_on_failure():
            current_stream = self._stream
            updated_stream = set_version(
                current_stream, get_version(current_stream), version
            )
            if (
                updated_stream != current_stream
                or get_version(updated_stream) == version
            ):
                self._stream = updated_stream
                self._version = version
                self._baseline_version = (
                    get_required_version(self._egress(updated_stream))
                    if can_need_newer_version(version)
                    else None
                )

        return self

    def generate_coordinate_grid(
        self, color: tuple[float, float, float] = (1, 0, 0), margin: float = 100
    ) -> PdfWrapper:
        """
        Generates a coordinate grid on the PDF, useful for debugging layout issues.

        The grid is drawn as page watermarks merged into the page content.
        Annotations, including widgets, keep their objects, so references to
        them, such as the AcroForm field tree, are unchanged. Registered fonts
        stay in the AcroForm resources and are not embedded again.

        Args:
            color (tuple[float, float, float]): The color of the grid lines, specified as an RGB
                tuple (default: red).
            margin (float): The margin around the grid, in points (default: 100).

        Returns:
            PdfWrapper: The `PdfWrapper` object, allowing for method chaining.

        Raises:
            InvalidInputError: If the color isn't three numbers from 0 to 1,
                the margin isn't a number greater than 0, or the margin is so
                small that the grid would have more than 100,000 coordinate
                labels on the PDF, or more content stream tokens on a page
                than pypdf parses. The error is also a `TypeError` for a value
                of the wrong type and a `ValueError` otherwise.
        """

        color = Color().check(color, "generate_coordinate_grid argument 'color'")
        subject = "generate_coordinate_grid argument 'margin'"
        Number(exclusive_minimum=0).check(margin, subject)
        check_coordinate_grid(self._stream, margin, subject)
        with self._restore_on_failure():
            self._stream = generate_coordinate_grid(self._stream, color, margin)

        return self

    def fill(
        self,
        data: Mapping[str, _FillValue] | Mapping[str | None, _FillValue],
        **kwargs: Unpack[_FillArguments],
    ) -> PdfWrapper:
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
        removed instead, as for a signature. Filling delegates to the
        lower-level filler, which draws signatures and those images onto the
        page and removes only the consumed widgets. Other annotations and
        unfilled signature/image fields are preserved. After image drawing, the
        widget cache is refreshed to remove consumed fields while retaining the
        middleware objects for surviving fields so subsequent style updates can
        still use them. With `readonly=True`, every remaining widget reports
        `readonly` as True.
        Supplied and retained values are prepared before any assignments or PDF
        hooks are applied, so an invalid choice index or ambiguous dropdown string
        leaves widget values, pending hooks, and PDF state unchanged. Only supplied
        values are assigned. If later processing raises, such as for an invalid
        image, widget values and the PDF are restored before the error propagates.
        Each image or signature file object that was read is then moved back to
        where it was, so the fill can be tried again. A widget whose value is one
        that can't be moved back, such as a pipe, gets the bytes that were read
        from it instead, in a new file object.

        Args:
            data (Mapping[str, _FillValue] | Mapping[str | None, _FillValue]): A dictionary
                where keys are form field names and values are the data to fill the fields with:
                a string, integer, or float for a text field, True or False for a checkbox, an
                option index for a radio group, an option index or a string for a dropdown, and
                a path, bytes, or a file-like object for an image or signature. None leaves a
                field as it is.
            **kwargs: Additional keyword arguments:
                - `readonly` (bool): Whether to make form fields read-only when filling
                  (default: False). False does not make existing read-only fields editable.

        Returns:
            PdfWrapper: The `PdfWrapper` object, allowing for method chaining.

        Raises:
            InvalidInputError: If `data` isn't a mapping, a keyword argument other than
                `readonly` is passed, `readonly` isn't True or False, or a value is of the wrong
                type for its field, as the field's `value_rule` describes, such as `"yes"` for a
                checkbox, which is also a `TypeError`; or a text value is longer than its
                field's maximum length, an integer dropdown or radio index is out of range, or a
                dropdown string matches options that differ, which is also a `ValueError`.
                Nothing is changed. If an image or signature can't be read, such as a path that
                doesn't exist or data that isn't an image, the error is also the `OSError` that
                reading it raised, which is its cause, and names the field. The widget values
                and the PDF are restored.
            UnsupportedFeatureError: If `readonly` is True and the parent fields of a field form
                a cycle, or the radio option to select has no on state in its normal appearance
                (`/N`). The error names the field and is also a `ValueError`. Nothing is
                changed.
        """

        reject_unsupported_kwargs(self, "fill", kwargs, ["readonly"])
        if not isinstance(data, Mapping):
            msg = (
                "fill argument 'data' must be a dictionary or other mapping, "
                f"not {type(data).__name__}."
            )
            raise InvalidInputTypeError(msg)
        readonly = Boolean().check(
            kwargs.get("readonly", False), "fill argument 'readonly'"
        )
        # None leaves a field as it is, so it is neither staged nor written
        data = {key: value for key, value in data.items() if value is not None}
        pending = [
            self.widgets[key].prepare_fill(value)
            for key, value in data.items()
            if key in self.widgets
        ]
        for key, widget in self.widgets.items():
            if key not in data:
                widget.validate_current_value()

        # A dropdown string can queue new choices when the prepared value
        # is applied. Those hooks need their own read before filling.
        batch_styles = not any(
            isinstance(value, str) and isinstance(self.widgets.get(key), Dropdown)
            for key, value in data.items()
        )
        reads = ImageReads()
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
        except Exception:
            # the widgets are restored, so the readers of the images that
            # were read are moved back for the next fill
            reads.rewind(self.widgets)
            raise

        if readonly:
            for widget in self.widgets.values():
                # the PDF already has the flag, so no hook is queued
                widget.__dict__["readonly"] = True

        return self

    def annotate(self, annotations: Sequence[AnnotationTypes]) -> PdfWrapper:
        """
        Adds annotations to the PDF.

        This method allows you to add various types of annotations (e.g., text
        annotations/sticky notes) to the PDF pages. The annotation objects are
        converted to PDF dictionaries and appended to the target pages.

        Every argument of every annotation, including its page, is checked
        before any annotation is added, so an annotation that can't be added
        adds none.

        Args:
            annotations (Sequence[AnnotationTypes]): A list of annotation objects
                to be added to the PDF.

        Returns:
            PdfWrapper: The `PdfWrapper` object, allowing for method chaining.

        Raises:
            InvalidInputError: If an item isn't an annotation, an argument is of
                the wrong type or out of range, a page isn't a page of the PDF,
                or a link doesn't have exactly one of `uri` and `page`. The
                error names the annotation by its position and is also a
                `TypeError` for a value of the wrong type and a `ValueError`
                otherwise.
        """

        annotations = check_placements(
            annotations,
            AnnotationTypes,
            "annotate argument 'annotations'",
            "an annotation, such as Annotations.TextAnnotation",
            self._page_count,
        )
        with self._restore_on_failure():
            self._stream = create_annotations(self._stream, annotations)

        return self

    def bulk_create_fields(self, fields: Sequence[FieldTypes]) -> PdfWrapper:
        """
        Creates multiple new form fields (widgets) on the PDF in a single operation.

        This method takes a list of field definition objects (`FieldTypes`),
        groups them by creation strategy, and then delegates each group to the
        internal `_bulk_create_fields` method. Signatures and images are processed
        separately because each constructs a different PDF annotation; checkboxes
        and radio groups are grouped together because they share ReportLab button
        handling; multiple dropdown fields are routed through the general creation
        path. Every argument of every field, including its page, is checked
        before any field is created. A field's name must not be empty or the
        key of a field of another type, including a field created before it,
        since a key gives access only to the field that comes last; fields of
        one type can share a key. Changes that apply to created fields, such
        as their fonts, are then applied, so a font that isn't available fails
        here rather than in `read()`. If creating any group or applying these
        changes raises, the PDF and widgets are restored, so no field is
        created.

        Args:
            fields (Sequence[FieldTypes]): A list of field definition objects
                (e.g., `TextField`, `CheckBoxField`, etc.) to be created.

        Returns:
            PdfWrapper: The `PdfWrapper` object, allowing for method chaining.

        Raises:
            InvalidInputError: If an item isn't a field, an argument is of the
                wrong type or out of range, a name is empty or the key of a
                field of another type, a page isn't a page of the PDF, a
                radio group's `x` and `y` have different lengths, or a font
                isn't a registered font, a font of the PDF, or the resource name
                of a font of the PDF. The error names the field and is also a
                `TypeError` for a value of the wrong type and a `ValueError`
                otherwise.
        """

        fields = check_placements(
            fields,
            FieldTypes,
            "bulk_create_fields argument 'fields'",
            "a field, such as Fields.TextField",
            self._page_count,
        )
        self._check_created_names(fields)

        needs_separate_creation = [
            CheckBoxField,
            RadioGroup,
            DropdownField,
            SignatureField,
            ImageField,
        ]
        needs_separate_creation_dict = defaultdict(list)
        general_creation = []

        for each in fields:
            if type(each) in needs_separate_creation:
                needs_separate_creation_dict[type(each)].append(each)
            else:
                general_creation.append(each)

        needs_separate_creation_dict[CheckBoxField] = needs_separate_creation_dict.pop(
            CheckBoxField, []
        ) + needs_separate_creation_dict.pop(RadioGroup, [])

        if (
            DropdownField in needs_separate_creation_dict
            and len(needs_separate_creation_dict[DropdownField]) > 1
        ):
            general_creation += needs_separate_creation_dict.pop(DropdownField, [])

        with self._restore_on_failure():
            for each in list(needs_separate_creation_dict.values()) + [
                general_creation
            ]:
                if each:
                    self._bulk_create_fields(each)
            # applies the queued changes of the created fields, such as fonts
            self._read()

        return self

    def _check_created_names(self, fields: list) -> None:
        """
        Checks that each field to create shares its key only with fields of its type.

        A created field has no parent, so its key is its name, with or without
        full names. A key gives access only to the field that comes last in the
        PDF, so the fields of another type with that key couldn't be filled or
        changed by it. Fields of one type that share a key are filled and
        changed together, so they are allowed. Each field is compared with the
        fields of the PDF and the fields before it in `fields`.

        Args:
            fields (list): The checked fields to create.

        Raises:
            InvalidInputError: If a field's name is the key of a field of
                another type. It is also a `ValueError`.
        """
        types = None
        for i, field in enumerate(fields):
            if types is None:
                # a field to create is on a page, so the PDF isn't empty
                types = get_key_types(self._stream, self.use_full_widget_name)
            kinds = types.setdefault(field.name, {})
            other = next((each for each in kinds if each is not field.MIDDLEWARE), None)
            if other is not None:
                msg = (
                    f"{field.describe(i)} argument 'name' must not be the key of a "
                    f"field of another type, such as {other.__name__} field "
                    f"'{field.name}'."
                )
                raise InvalidInputValueError(msg)
            kinds[field.MIDDLEWARE] = None

    def _check_font_resources(self, widgets: list) -> None:
        """
        Checks that each font resource name given to a created field exists.

        A font is looked up as `_font_resource` describes, as the font change
        does, so a registered font is found by its name, even one starting
        with a slash. A font starting with a slash that isn't found is used as
        the resource name in the field's default appearance, so it must be a
        font resource of the PDF's AcroForm, or the font the created field
        already uses, which its own appearance provides. Other fonts that
        aren't found are rejected when the font change is applied. This runs
        after the fields are created and before their changes are queued.

        Args:
            widgets (list): The creation widgets of the created fields.

        Raises:
            InvalidInputError: If such a font is neither. It is also a
                `ValueError`.
        """

        resources = None
        for widget in widgets:
            for name, font in widget.hook_params:
                if not self._is_unresolved_font(widget, name, font):
                    continue
                if resources is None:
                    resources = get_font_resource_names(self._stream)
                if font not in resources:
                    created = self.widgets[widget.name]
                    msg = (
                        f"{field_label(widget.name, created)} argument 'font' must "
                        "be a registered font, a font of the PDF, or the resource "
                        f"name of a font of the PDF, not {font!r}."
                    )
                    raise InvalidInputValueError(msg)

    def _is_unresolved_font(self, widget: Any, name: str, font: Any) -> bool:
        """
        Checks whether a created field's font must be a font resource of the PDF.

        Args:
            widget (Any): The creation widget of the created field.
            name (str): The name of one of its hook parameters.
            font (Any): The parameter's value.

        Returns:
            bool: True for a font starting with a slash that the created field
                doesn't already use, and that isn't found as `_font_resource`
                describes.
        """
        if name != "font" or not font.startswith("/"):
            return False
        created = self.widgets[widget.name]
        return not (
            (isinstance(created, (Text, Dropdown)) and font == created.font)
            or self._font_resource(font) is not None
        )

    def _bulk_create_fields(self, fields: Sequence[FieldTypes]) -> PdfWrapper:
        """
        Internal method to create multiple new form fields (widgets) on the PDF in a single
        operation.

        This method takes a list of field definition objects (`FieldTypes`),
        converts them into widget objects, creates page-aligned watermark PDFs for
        those widgets, copies the generated widget annotations into the current PDF,
        refreshes the widget cache, and applies any hook parameters captured during
        field construction.

        Args:
            fields (Sequence[FieldTypes]): A list of field definition objects
                (e.g., `TextField`, `CheckBoxField`, etc.) to be created.

        Returns:
            PdfWrapper: The `PdfWrapper` object, allowing for method chaining.
        """

        widgets = []
        for field in fields:
            field_dict = asdict(field)
            widget_class = get_builder(type(field), field_dict["_widget_class"])
            name = field_dict.pop("name")
            page_number = field_dict.pop("page_number")
            x = field_dict.pop("x")
            y = field_dict.pop("y")
            widgets.append(
                widget_class(
                    name=name,
                    page_number=page_number,
                    x=x,
                    y=y,
                    **{k: v for k, v in field_dict.items() if v is not None},
                )
            )

        watermarks = widgets[-1].bulk_watermarks(widgets, self._read())
        # Case: List of watermark PDFs, each corresponding to an output page.
        self._stream = copy_watermark_widgets(
            self._read(),
            watermarks,
            [widget.name for widget in widgets],
        )

        self._init_helper()
        self._check_font_resources(widgets)

        for widget in widgets:
            for k, v in widget.hook_params:
                setattr(self.widgets[widget.name], k, v)

        return self

    def remove_fields(self, keys: list[str]) -> PdfWrapper:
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
        """

        keys = _check_keys(keys, "remove_fields argument 'keys'")
        with self._restore_on_failure(defer=True):
            self._stream = remove_widgets_by_keys(
                self._stream, keys, self.use_full_widget_name
            )
            self._init_helper()

        return self

    def update_widget_key(
        self, old_key: str, new_key: str, index: int = 0
    ) -> PdfWrapper:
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
            InvalidOperationError: Raised when full widget names are used for
                lookup. It is also a `NotImplementedError`.
        """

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

    def commit_widget_key_updates(self) -> PdfWrapper:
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
            InvalidOperationError: Raised when full widget names are used for
                lookup. It is also a `NotImplementedError`.
        """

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
                    f"field '{old_key}' must not be the key of a field of "
                    f"another type, such as {other.__name__} field '{new_key}'."
                )
                raise InvalidInputValueError(msg)

    def draw(self, elements: Sequence[RawTypes]) -> PdfWrapper:
        """
        Draws raw elements (text, images, etc.) directly onto the PDF pages.

        This method is the primary mechanism for drawing non-form field content.
        It takes a list of raw element objects, temporarily registers the latest
        custom font of each name for ReportLab drawing, renders the elements onto
        page watermarks, and merges those watermarks into the page content.
        Annotations, including widgets, keep their objects, so references to
        them, such as the AcroForm field tree, are unchanged. Registered fonts
        stay in the AcroForm resources and are not embedded again.

        Every argument of every element, including its page, the font of text,
        and the data of an image, is checked before anything is drawn, so an
        element that can't be drawn draws none. If drawing still fails, such as
        for image data that isn't an image, the PDF and the widgets' pending
        changes are restored before the error is raised.

        Args:
            elements (Sequence[RawTypes]): A list of raw elements to draw (e.g., [RawText(...),
                RawImage(...)]).

        Returns:
            PdfWrapper: The `PdfWrapper` object, allowing for method chaining.

        Raises:
            InvalidInputError: If an item isn't a raw element, an argument is of
                the wrong type or out of range, a page isn't a page of the PDF,
                the font of text is neither a registered font nor a standard
                PDF font, or reading an image doesn't give bytes. The error
                names the element by its position and is also a `TypeError`
                for a value of the wrong type and a `ValueError` otherwise.
            OSError: If an image path can't be opened, such as
                `FileNotFoundError`.
        """

        elements = check_placements(
            elements,
            RawTypes,
            "draw argument 'elements'",
            "a raw element, such as RawElements.RawText",
            self._page_count,
        )
        with self._restore_on_failure():
            # Only the latest registration of a name can be drawn.
            with temporary_font_registration(
                list(dict(self._font_register_events).items())
            ) as font_mapping:
                for i, each in enumerate(elements):
                    if isinstance(each, RawText):
                        each.check_font(i, font_mapping)
                watermarks = create_watermarks_and_draw(
                    self._stream, [each.to_draw for each in elements], font_mapping
                )

            self._stream = merge_watermarks_with_pdf(self._stream, watermarks)

        return self

    def register_font(
        self,
        font_name: str,
        ttf_file: bytes | str | PathLike | BinaryIO,
    ) -> PdfWrapper:
        """
        Registers a custom font for use in the PDF.

        Valid TrueType font data is embedded into the PDF's AcroForm resources and
        recorded under the user-provided `font_name`. Registering the same name
        and font bytes again reuses the embedded resource and the bytes kept from
        the first registration. The registration input is kept so the font can be
        used for drawing and registered again on wrappers created from this one,
        such as pages and merged PDFs, which use the font they
        already have rather than embedding it again. A font registered while
        `need_appearances` is disabled gets the font metrics that appearance generation
        uses in `read()` output once it is enabled. Invalid font streams are ignored,
        but a missing font path raises.

        Args:
            font_name (str): The name of the font. This name will be used to reference the font
                when drawing text.
            ttf_file (bytes | str | PathLike | BinaryIO): The TTF file data, provided as either:
                - bytes: The raw TTF file data as a byte string.
                - str | PathLike: The file path to the TTF file.
                - BinaryIO: An open file-like object containing the TTF file data.

        Returns:
            PdfWrapper: The `PdfWrapper` object, allowing for method chaining.

        Raises:
            InvalidInputError: If the font name isn't a string, or the font input type is
                unsupported, which is also a `TypeError`. If the font path cannot be opened, it is
                also the `OSError` that opening it raised, such as `FileNotFoundError`, which is
                its cause.
        """

        String().check(font_name, "register_font argument 'font_name'")
        subject = "register_font argument 'ttf_file'"
        BinarySource().check(ttf_file, subject)
        with translating(InvalidInputError, subject):
            ttf_file = fp_or_f_obj_or_stream_to_stream(ttf_file)

        if validate_font(font_name, ttf_file) if ttf_file is not None else False:
            registration = (font_name, ttf_file)
            replay_name = self._embedded_fonts.get(registration)
            # Page and merge copies already own the embedded resource.
            # Recording its alias must not flush their queued edits.
            with self._restore_on_failure() if replay_name is None else nullcontext():
                self._ensure_available_fonts_loaded()
                new_font_name = replay_name or self._font_resources.get(registration)
                if new_font_name is None:
                    self._stream, new_font_name = register_font_acroform(
                        self._stream, ttf_file, self.need_appearances
                    )
                    if not self.need_appearances:
                        self._fonts_without_metrics[new_font_name] = ttf_file
                self._available_fonts[font_name] = new_font_name
                events = self._font_register_events
                if registration in self._font_resources:
                    # A repeat keeps the bytes stored first and moves to the
                    # end, where the latest registration selects the font.
                    registration = events.pop(events.index(registration))
                events.append(registration)
                self._font_resources[registration] = new_font_name

        return self


class MergeResult(NamedTuple):
    """
    The result of `PdfArray.merge`.

    Attributes:
        pdf (PdfWrapper): The merged PDF, a new wrapper.
        names (list[dict]): For each wrapper of the list, in order, the key in
            `pdf` of each key of its `widgets`. An empty wrapper has no
            widgets.
    """

    pdf: PdfWrapper
    names: list[dict]


# Lists of the same PDF share a lock so concurrent requests build a page
# once. A fixed pool keeps no reference to the PDFs it protects.
_PAGE_LOCKS = tuple(Lock() for _ in range(8))

# the attribute of a page of `PdfWrapper.pages` that isn't built yet, which
# holds its `_PendingPage`. It isn't a valid name, so code that sets an
# attribute by name can't use it
_PAGE_STATE = "<PyPDFForm page built when used>"

# held while a built page's attributes and class are given to the object in
# the list, so another thread waits until it has both
_PUBLISH_LOCK = Lock()


class _PendingPage:
    """
    Builds a page of `PdfWrapper.pages` the first time it is used.

    Attributes:
        build_page (Callable[[int], PdfWrapper]): Creates the page at an index.
        index (int): The page's index.
        lock (Lock): Shared by the pages of one list, so a page is built once
            and one page is built at a time.
    """

    def __init__(
        self,
        build_page: Callable[[int], PdfWrapper],
        index: int,
        lock: Lock,
    ) -> None:
        """
        Holds what builds a page.

        Args:
            build_page (Callable[[int], PdfWrapper]): Creates the page at an
                index.
            index (int): The page's index.
            lock (Lock): Shared by the pages of one list.
        """
        super().__init__()
        self.build_page = build_page
        self.index = index
        self.lock = lock

    def build(self, page: _UnbuiltPage) -> None:
        """
        Builds the page, unless another thread has built it.

        The page is created with `build_page`, and the object in the list
        gets its attributes and becomes a `PdfWrapper`. If building raises,
        the object stays as it was, so using it again raises again.

        Args:
            page (_UnbuiltPage): The object in the list.
        """
        with self.lock:
            if object.__getattribute__(page, "__dict__").get(_PAGE_STATE) is self:
                built = self.build_page(self.index)
                with _PUBLISH_LOCK:
                    object.__setattr__(page, "__dict__", vars(built))
                    object.__setattr__(page, "__class__", PdfWrapper)


class _UnbuiltPage(PdfWrapper):
    """
    A page of `PdfWrapper.pages` that isn't built yet.

    `pages` puts one in its list for every page, so code that gets an item of
    the list in any way, such as `operator.concat([], pdf.pages)`, gets a
    page. Reading, setting, or deleting any of its attributes builds it
    first, and that includes the lookups that copying and pickling do. Once
    built, it is a `PdfWrapper`, so other wrappers never run these hooks.
    """

    def __getattribute__(self, name: str) -> Any:
        """
        Builds the page, then gets an attribute as a `PdfWrapper` does.

        Args:
            name (str): The name of the attribute.

        Returns:
            Any: The attribute of the built page.
        """

        _build_page(self)
        return PdfWrapper.__getattribute__(self, name)

    def __setattr__(self, name: str, value: Any) -> None:
        """
        Builds the page, then sets an attribute as a `PdfWrapper` does.

        Args:
            name (str): The name of the attribute.
            value (Any): The value of the attribute.
        """

        _build_page(self)
        PdfWrapper.__setattr__(self, name, value)

    def __delattr__(self, name: str) -> None:
        """
        Builds the page, then deletes an attribute as a `PdfWrapper` does.

        Args:
            name (str): The name of the attribute.
        """

        _build_page(self)
        PdfWrapper.__delattr__(self, name)

    def __repr__(self) -> str:
        """
        Describes the page as it will be once built, without building it.

        Python's own `repr` is used, so the address is written the way this
        platform writes it, and only the class name is changed.

        Returns:
            str: What `repr` gives for the built page, the same object.
        """

        unbuilt = f"{_UnbuiltPage.__module__}.{_UnbuiltPage.__qualname__}"
        built = f"{PdfWrapper.__module__}.{PdfWrapper.__qualname__}"
        return object.__repr__(self).replace(unbuilt, built, 1)


def _build_page(page: _UnbuiltPage) -> None:
    """
    Builds a page of `PdfWrapper.pages` that isn't built yet.

    Args:
        page (_UnbuiltPage): The page.

    Raises:
        UnsupportedFeatureError: If the page can't be extracted, as
            `PdfWrapper.pages` describes.
    """
    pending = object.__getattribute__(page, "__dict__").get(_PAGE_STATE)
    if isinstance(pending, _PendingPage):
        pending.build(page)
    # another thread may be giving the page its attributes and class
    with _PUBLISH_LOCK:
        pass


def _build_if_pending(item: object) -> None:
    """
    Builds an item of a `PdfArray` if it is a page that isn't built yet.

    Args:
        item (object): The item.

    Raises:
        UnsupportedFeatureError: If the page can't be extracted, as
            `PdfWrapper.pages` describes.
    """
    if isinstance(item, _UnbuiltPage):
        _build_page(item)


class PdfArray(list):
    """
    A specialized list subclass designed to hold PdfWrapper objects.

    When sliced, this list merges the PdfWrapper objects of the slice,
    returning only the merged PdfWrapper. If the slice is empty, it returns
    None, and if it has one item, that item. For non-slice indexing, it
    behaves like a standard list.

    The list that `PdfWrapper.pages` returns has a page object for every page,
    and each page is built the first time it is used. Taking a page or a
    slice, and looping, build the pages they reach right away, so an error
    that a page raises comes then.
    """

    def __iter__(self) -> Iterator[Any]:
        """
        Iterates over the items as a list does, building each page as it is reached.

        Returns:
            Iterator[Any]: The items in order.
        """

        return self._building(super().__iter__())

    def __reversed__(self) -> Iterator[Any]:
        """
        Iterates over the items backwards as a list does, building each page as it is reached.

        Returns:
            Iterator[Any]: The items in reverse order.
        """

        return self._building(super().__reversed__())

    @staticmethod
    def _building(items: Iterator[Any]) -> Iterator[Any]:
        """
        Yields items, building each page before it is yielded.

        Args:
            items (Iterator[Any]): The list's own iterator.

        Yields:
            Any: Each item.
        """

        for item in items:
            _build_if_pending(item)
            yield item

    def __getitem__(self, key: Any) -> list | Any:
        """
        Retrieves an item or a slice of items from the list.

        If the key is a slice, it merges the PdfWrapper objects in the slice
        and returns the merged PdfWrapper. Unlike `merge`, which also compares
        root names, it renames only the fields whose key or full name an
        earlier item has, by the last part of their own name, so pages of one
        form that share a root field keep their other names.
        If the key is an index, it returns the PdfWrapper at that index.
        In the list that `PdfWrapper.pages` returns, a page is built the first
        time it is taken, and a slice builds only its own pages.

        Args:
            key (int | slice): The index or slice to retrieve.

        Returns:
            PdfWrapper | list | Any: A single merged PdfWrapper if sliced,
                                          or the item at the index if indexed.

        Raises:
            InvalidInputError: If a slice's items can't be merged, as for `merge`.
            UnsupportedFeatureError: If a page of `PdfWrapper.pages` that is
                taken can't be extracted, as `PdfWrapper.pages` describes.
        """

        if isinstance(key, slice):
            wrappers = super().__getitem__(key)
            for each in wrappers:
                _build_if_pending(each)
            if len(wrappers) > 1:
                merged = PdfArray(wrappers)._merge(widgets_only=True)  # noqa: SLF001
                return merged.pdf
            return wrappers[0] if wrappers else None
        item = super().__getitem__(key)
        _build_if_pending(item)
        return item

    def merge(self, *, fail_on_duplicate_names: bool = False) -> MergeResult:
        """
        Merges all PdfWrapper objects in the list into a new PdfWrapper, naming
        fields predictably.

        The wrappers in the list don't change: queued widget changes are
        applied to copies, so the result has them and the wrappers keep them
        queued, and queued key updates aren't committed. The wrappers that
        aren't empty must all use full widget names or all not. Links to
        internal pages keep pointing to the same pages in the merged PDF. When
        more than one wrapper isn't empty, the merged PDF doesn't keep the
        names of named destinations, so a link that goes to one goes straight
        to the place.

        A field of a wrapper collides when an earlier wrapper has its key, a
        root field with its name, or a field with its full name. Below a root
        field without a name, the outermost fields with one count as root
        fields, and so do the root fields of the widgets on the pages, so
        every full name in the result is unique.

        Colliding fields are renamed: the first part between periods of a
        colliding key or name that isn't empty, such as `a` of `a.x` or `x`
        of `.x`, is replaced by `<part>-<n>` wherever it is a part of a field
        name of the wrapper. Form actions that name a renamed field get its
        new name, but JavaScript doesn't. The fields below a renamed root
        field move with it, and the fields that a key reaches keep one key.
        `n` counts the wrappers that rename the part, so the first of them
        gets `<part>-1` and the next `<part>-2`, skipping a number that would
        give a part of a name or key that a wrapper has, such as `a-1` of a
        field named `a-1.x`, so no new key is one that a wrapper has. A field
        without a name keeps it, and a colliding key or name with only
        periods, such as `.`, can't be renamed.

        With `fail_on_duplicate_names`, a collision raises instead. Each
        wrapper is compared with the earlier wrappers as they are, so the
        error also lists a collision that renaming an earlier wrapper would
        avoid.

        The result has the fonts of every form, so fields keep their fonts. A
        font whose resource name, such as `/F1`, is another font in an earlier
        wrapper gets a new name.

        Empty wrappers are skipped. The result uses the user parameters and
        the names of the registered fonts of the first wrapper that isn't
        empty, and is encrypted the way the first encrypted wrapper is, as
        `read()` describes. Fields without widgets follow the same naming rules
        and have no entries in the returned widget keys. Calculation orders
        refer to the merged fields in input order.
        An empty list gives an empty wrapper, and a list with one wrapper
        that isn't empty an independent copy of it.

        The result's PDF version is the newest of the wrappers' versions.
        Operations still raise it for newer features they added to a wrapper,
        or add later. Of the wrappers' catalogs, the result keeps the newest
        `/Version`, and every extension in `/Extensions`. For an extension
        older than PDF 2.0, such as Adobe's, it keeps only the highest level.

        Args:
            fail_on_duplicate_names (bool): Whether to raise when fields
                collide, rather than renaming them. Defaults to False.

        Returns:
            MergeResult: The merged PDF and, for each wrapper, the keys of its
                widgets in the merged PDF.

        Raises:
            InvalidInputError: If an item isn't a `PdfWrapper`, or
                `fail_on_duplicate_names` isn't a boolean, which is also a
                `TypeError`, or wrappers that aren't empty differ in
                `use_full_widget_name`, which is also a `ValueError`.
            InvalidOperationError: If `fail_on_duplicate_names` is True and
                fields collide. The error lists the colliding keys of each wrapper,
                then the colliding root names that aren't the start of one of
                them and the other colliding full names, and is also a
                `ValueError`.
            UnsupportedFeatureError: If fields are renamed and a colliding
                key or name has only periods, such as `.`, or if a field list
                or calculation order has invalid types. Also raised if page
                content or another copied object refers to the source page
                tree or indirect AcroForm. It is also a `ValueError`.
        """

        Boolean().check(
            fail_on_duplicate_names,
            "PdfArray.merge argument 'fail_on_duplicate_names'",
        )
        return self._merge(fail_on_duplicate_names=fail_on_duplicate_names)

    def _check_items(self) -> None:
        """
        Checks that every item is a `PdfWrapper`.

        Raises:
            InvalidInputError: If an item isn't. It is also a `TypeError`.
        """
        for i, each in enumerate(self):
            if not isinstance(each, PdfWrapper):
                msg = f"PdfArray item {i} must be a PdfWrapper, not {type(each).__name__}."
                raise InvalidInputTypeError(msg)

    def _merge(
        self, *, fail_on_duplicate_names: bool = False, widgets_only: bool = False
    ) -> MergeResult:
        """
        Merges the wrappers, as `merge` describes.

        Args:
            fail_on_duplicate_names (bool): Whether to raise when fields
                collide, rather than renaming them. Defaults to False.
            widgets_only (bool): Whether only the keys and full names of widgets
                collide, not root names, as for a slice. Defaults to False.

        Returns:
            MergeResult: The merged PDF and the keys in it.
        """

        self._check_items()
        if not self:
            return MergeResult(PdfWrapper(), [])

        # pylint: disable=W0212
        filled = [i for i, each in enumerate(self) if each._stream]  # noqa: SLF001
        # Every item was validated above. We only use integer indexes here,
        # so PdfArray's special behavior for slices doesn't apply.
        wrappers = cast("Sequence[PdfWrapper]", self)
        first = wrappers[filled[0] if filled else 0]
        use_full_widget_name = first.use_full_widget_name
        for i in filled:
            if wrappers[i].use_full_widget_name != use_full_widget_name:
                msg = (
                    f"PdfArray.merge needs one use_full_widget_name, but "
                    f"item {filled[0]} has {use_full_widget_name} and item {i} "
                    f"has {not use_full_widget_name}."
                )
                raise InvalidInputValueError(msg)

        # a wrapper with queued widget changes is read through a copy, which
        # applies them, so the wrapper keeps them queued
        read = [
            each._copy(pending=True)  # noqa: SLF001
            if any(widget.hooks_to_trigger for widget in each.widgets.values())
            else each
            for each in self
        ]
        streams = [each._read() for each in read]  # noqa: SLF001
        renamed = rename_collisions(
            streams, use_full_widget_name, not fail_on_duplicate_names, widgets_only
        )
        if fail_on_duplicate_names and any(renamed.collisions):
            msg = (
                "PdfArray.merge argument 'fail_on_duplicate_names' is True, but "
                "fields have the same names as an earlier input's: "
                f"{_describe_by_input(renamed.collisions)}."
            )
            raise InvalidOperationValueError(msg)
        if any(renamed.unrenamable):
            msg = (
                "PdfArray.merge can't rename a name or key with only "
                "periods, but these collide with an earlier input's: "
                f"{_describe_by_input(renamed.unrenamable)}."
            )
            raise UnsupportedFeatureValueError(msg)

        if len(filled) > 1:
            fonts_without_metrics: dict[str, bytes] = {
                fonts.get(name, cast("str", name)): ttf_stream
                for each, fonts in zip(read, renamed.fonts, strict=True)
                for name, ttf_stream in each._fonts_without_metrics.items()  # noqa: SLF001
            }
            # the first that is encrypted, so an encrypted input's permissions
            # are kept
            encryption = next(
                (
                    each._encryption  # noqa: SLF001
                    for each in self
                    if each._encryption is not None  # noqa: SLF001
                ),
                None,
            )
            # Private, so merging keeps wrapper state without a public method.
            pdf = first._from_merged(  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001
                merge_pdfs(renamed.streams),
                fonts_without_metrics,
                encryption,
                [read[i] for i in filled],
                [streams[i] for i in filled],
            )
        elif filled and read[filled[0]] is not first:
            pdf = read[filled[0]]  # the copy, already independent
        else:
            pdf = first._copy()  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001
        return MergeResult(pdf, renamed.names)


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


def _describe_by_input(names: list[list[str]]) -> str:
    """
    Describes the names of fields of each input, for an error.

    Args:
        names (list[list[str]]): The names of each input.

    Returns:
        str: Such as `input 1 has 'a', 'b'; input 2 has 'c'`, leaving out the
            inputs without names.
    """
    return "; ".join(
        f"input {i} has {', '.join(repr(name) for name in each)}"
        for i, each in enumerate(names)
        if each
    )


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
