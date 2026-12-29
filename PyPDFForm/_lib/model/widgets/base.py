"""
Module containing base classes for middleware.

This module defines the base class for form widgets, which are used to
represent form fields in a PDF document. The Widget class provides
common attributes and methods for all form widgets, such as name, value,
and schema definition.
"""

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import (
    Any,
    Generic,
    Literal,
    NamedTuple,
    TextIO,
    TypeVar,
    overload,
)

from ...core.constants import ScriptHook
from ...core.errors import (
    InvalidInputAttributeError,
    InvalidInputTypeError,
    field_label,
    signed_pdf_error,
)
from ...core.inputs import Readable
from ...core.rules.properties import Boolean, Number, Script, String, nullable
from ...core.rules.sequences import Choice
from ...core.rules.values import ValueRule

# the attribute that marks the widgets of a signed PDF, which reject changes
IN_SIGNED_PDF = "_in_signed_pdf"


class FontChange(NamedTuple):
    """
    A font assigned to a text field or dropdown, as the wrapper passes it to
    `update_text_field_font`.

    Attributes:
        name (str): The font as assigned, such as `Courier` or `/F1`.
        resource (str | None): The resource name of the registered font or
            the font of the PDF with that name, such as `/F1`, or None when no
            font has it.
    """

    name: str
    resource: str | None


NumericHook = Literal[
    "update_field_x",
    "update_field_y",
    "update_field_width",
    "update_field_height",
    "update_check_radio_size",
    "update_text_field_font_size",
]
FlagHook = Literal[
    "update_field_readonly",
    "update_field_required",
    "update_field_hidden",
    "update_text_field_multiline",
    "update_text_field_comb",
]
IntegerHook = Literal["update_text_field_alignment", "update_text_field_max_length"]
TooltipHook = Literal["update_field_tooltip"]
FontHook = Literal["update_text_field_font"]
ColorHook = Literal["update_text_field_font_color"]
ChoicesHook = Literal["update_dropdown_choices"]
PropertyHook = (
    NumericHook
    | FlagHook
    | ScriptHook
    | IntegerHook
    | TooltipHook
    | FontHook
    | ColorHook
    | ChoicesHook
)
PropertyUpdate = (
    tuple[NumericHook, float]
    | tuple[FlagHook, bool]
    | tuple[ScriptHook, str | Readable[object]]
    | tuple[TooltipHook, str | None]
    | tuple[IntegerHook, int | None]
    | tuple[FontHook, str | FontChange]
    | tuple[ColorHook, tuple[float, float, float]]
    | tuple[ChoicesHook, tuple[Choice, ...]]
)
"""A queued hook and its validated argument. Radio geometry is scalar here."""


_Argument = TypeVar("_Argument")


@overload
def property_update(hook: NumericHook, value: float) -> tuple[NumericHook, float]: ...


@overload
def property_update(hook: FlagHook, value: bool) -> tuple[FlagHook, bool]: ...


@overload
def property_update(
    hook: ScriptHook, value: str | Readable[object]
) -> tuple[ScriptHook, str | Readable[object]]: ...


@overload
def property_update(
    hook: TooltipHook, value: str | None
) -> tuple[TooltipHook, str | None]: ...


@overload
def property_update(
    hook: IntegerHook, value: int | None
) -> tuple[IntegerHook, int | None]: ...


@overload
def property_update(
    hook: FontHook, value: str | FontChange
) -> tuple[FontHook, str | FontChange]: ...


@overload
def property_update(
    hook: ColorHook, value: tuple[float, float, float]
) -> tuple[ColorHook, tuple[float, float, float]]: ...


@overload
def property_update(
    hook: ChoicesHook, value: tuple[Choice, ...]
) -> tuple[ChoicesHook, tuple[Choice, ...]]: ...


def property_update(
    hook: PropertyHook, value: _Argument
) -> tuple[PropertyHook, _Argument]:
    """
    Pairs a property hook with its argument for the next PDF update.

    The overloads describe the argument each hook accepts. The widget checks
    the value against the property's rule before calling this function.

    Args:
        hook (PropertyHook): The name of the hook that updates the PDF.
        value (_Argument): The validated argument to pass to the hook.

    Returns:
        PropertyUpdate: The hook name and its argument, ready to queue.
    """
    return hook, value


_Value = TypeVar("_Value")


@dataclass(frozen=True)
class PreparedValue(Generic[_Value]):
    """
    Represents a widget value prepared for assignment.

    Preparation validates and normalizes the value without changing the widget.
    Dropdown updates can also include replacement choices, which are stored and
    queued for PDF updates only when the prepared value is applied.

    Attributes:
        value (_Value | None): The value to store in the widget.
        choices (tuple[Choice, ...] | None): Replacement dropdown choices, or None when the
            choices should remain unchanged.
    """

    value: _Value | None
    choices: tuple[Choice, ...] | None = None


# Keep the existing widget methods available through PdfWrapper.widgets.
# pylint: disable-next=too-many-instance-attributes,too-many-public-methods
class Widget(Generic[_Value]):
    """
    Base class for form widget.

    The Widget class provides a base implementation for middleware objects
    built from existing PDF form fields. It stores extracted field state,
    queues hook calls when mutable attributes are changed, and exposes schema
    and sample-data helpers used by `PdfWrapper`. Each queued property keeps
    its committed value so a failed update can be reverted.

    Attributes:
        TYPE_SPECIFIC_PROPERTIES (frozenset): Properties supported only by this
            widget type and its subclasses. Subclasses declare their own.
        GEOMETRY_PROPERTIES (frozenset): Coordinates and dimensions.
            Subclasses add their own, such as `size`. A radio group stores
            the ones read back from the PDF as one value per option.
        PROPERTY_RULES (dict): The rule that checks the values of each hooked
            property, from `core/rules/`, such as `Boolean()` for `readonly`.
            Subclasses add rules for their own properties.
        READ_PROPERTIES (frozenset): Hooked properties read back from the PDF
            when a wrapper is opened, by the `_populate_*` functions in
            `inspect.py`. Other hooked properties, such as fonts and
            JavaScript, exist only on the widget.
        CLEARABLE_PROPERTIES (frozenset): Read properties that are absent from
            the PDF when None. Assigning None removes them from the PDF.
        LOCAL_SETTINGS (frozenset): Settings without hooks that exist only on
            the widget, such as `preserve_aspect_ratio`. They are kept when the
            widget is rebuilt from the PDF.
        SETTING_RULES (dict): The rule that checks the values of each local
            setting, which can't be None.
    """

    TYPE_SPECIFIC_PROPERTIES = frozenset()
    GEOMETRY_PROPERTIES = frozenset({"x", "y", "width", "height"})
    PROPERTY_RULES = {
        "x": Number(),
        "y": Number(),
        "width": Number(minimum=0),
        "height": Number(minimum=0),
        "readonly": Boolean(),
        "required": Boolean(),
        "hidden": Boolean(),
        "tooltip": String(),
        **{
            f"on_{event}_javascript": Script()
            for event in (
                "hovered_over",
                "hovered_off",
                "mouse_pressed",
                "mouse_released",
                "focused",
                "blurred",
            )
        },
    }
    READ_PROPERTIES = GEOMETRY_PROPERTIES | {
        "readonly",
        "required",
        "hidden",
        "tooltip",
    }
    CLEARABLE_PROPERTIES = frozenset({"tooltip"})
    LOCAL_SETTINGS = frozenset()
    SETTING_RULES = {}
    _ALL_TYPE_SPECIFIC_PROPERTIES = set()

    def __init_subclass__(cls, **kwargs) -> None:
        """
        Registers the type-specific properties declared by a subclass.

        The registry holds the properties declared by every widget type, so a
        widget can reject properties that only other widget types support.

        Args:
            **kwargs: Keyword arguments passed to the parent hook.
        """
        super().__init_subclass__(**kwargs)
        Widget._ALL_TYPE_SPECIFIC_PROPERTIES.update(cls.TYPE_SPECIFIC_PROPERTIES)

    def __init__(
        self,
        name: str | None,
        value: _Value | None = None,
    ) -> None:
        """
        Initialize a new widget.

        The constructor initializes common metadata, geometry, JavaScript hook
        attributes, and the map from public attribute names to hook functions.

        Args:
            name (str | None): The name of the widget.
            value (_Value | None): The initial value of the widget. Defaults to None.
        """
        super().__init__()
        # Keep the hook map name used by existing widgets and their subclasses.
        # pylint: disable-next=invalid-name
        self.SET_ATTR_TRIGGER_HOOK_MAP: dict[str, PropertyHook] = {
            "x": "update_field_x",
            "y": "update_field_y",
            "width": "update_field_width",
            "height": "update_field_height",
            "readonly": "update_field_readonly",
            "required": "update_field_required",
            "hidden": "update_field_hidden",
            "tooltip": "update_field_tooltip",
            "on_hovered_over_javascript": "update_field_on_hovered_over_javascript",
            "on_hovered_off_javascript": "update_field_on_hovered_off_javascript",
            "on_mouse_pressed_javascript": "update_field_on_mouse_pressed_javascript",
            "on_mouse_released_javascript": "update_field_on_mouse_released_javascript",
            "on_focused_javascript": "update_field_on_focused_javascript",
            "on_blurred_javascript": "update_field_on_blurred_javascript",
        }
        self._committed_values = {}

        self._name = name
        self._value = value

        self.tooltip: str | None = None
        self.readonly: bool | None = None
        self.required: bool | None = None
        self.hidden: bool | None = None
        self.hooks_to_trigger: list[PropertyUpdate] = []

        # coordinate & dimension
        self.page_number: int | None = None
        self.x: float | list[float] | None = None
        self.y: float | list[float] | None = None
        self.width: float | list[float] | None = None
        self.height: float | list[float] | None = None

        # javascript
        self.on_hovered_over_javascript: str | TextIO | None = None
        self.on_hovered_off_javascript: str | TextIO | None = None
        self.on_mouse_pressed_javascript: str | TextIO | None = None
        self.on_mouse_released_javascript: str | TextIO | None = None
        self.on_focused_javascript: str | TextIO | None = None
        self.on_blurred_javascript: str | TextIO | None = None

    def __setattr__(self, name: str, value: Any) -> None:
        """
        Set an attribute on the widget.

        This method overrides the default __setattr__ method. After the widget
        is constructed, assigning a hooked property validates the value with
        `prepare_property` and queues a hook that applies it to the PDF on the
        next read. The property's committed value is kept until the hook is
        applied or reverted. None is accepted only for clearable properties,
        whose hook then clears the property. Type-specific properties that the
        widget does not support are rejected before any change. A widget of
        a signed PDF rejects every hooked property, whatever its value, since
        applying it would change the PDF. A local setting, such as
        `preserve_aspect_ratio`, is checked by its rule in `SETTING_RULES`.

        Args:
            name (str): The name of the attribute.
            value (Any): The value of the attribute.

        Raises:
            InvalidInputError: Raised when the widget type does not support
                the property, which is also an `AttributeError`; when a
                property that can't be cleared is set to None, or a value is
                of the wrong type, which is also a `TypeError`; or when a value
                is out of range, not finite, or of the wrong length, which is
                also a `ValueError`. The error names the field.
            InvalidOperationError: Raised when the widget is of a signed PDF
                and the property has a hook. It is also a `ValueError`. The
                error names the field.
        """
        self.check_property_supported(name)

        # attributes are first assigned during construction, without hooks
        if name in self.__dict__ and name in self.SET_ATTR_TRIGGER_HOOK_MAP:
            self.check_unsigned(name)
            value, update = self.prepare_property(name, value)
            self._committed_values.setdefault(name, self.__dict__[name])
            self.hooks_to_trigger.append(update)
        elif name in self.SETTING_RULES:
            subject = f"{field_label(self.name, self)} property '{name}'"
            if value is None:
                msg = f"{subject} cannot be None."
                raise InvalidInputTypeError(msg)
            value = self.SETTING_RULES[name].check(value, subject)

        super().__setattr__(name, value)

    def check_unsigned(self, name: str) -> None:
        """
        Checks that a property can change, since the widget isn't of a signed PDF.

        Args:
            name (str): The name of the property.

        Raises:
            InvalidOperationError: If the widget is of a signed PDF. It is also
                a `ValueError`. The error names the field and the property.
        """
        if self.__dict__.get(IN_SIGNED_PDF):
            label = f"{field_label(self.name, self)} property '{name}'"
            msg = f"{label} cannot be changed"
            raise signed_pdf_error(msg)

    def prepare_property(self, name: str, value: Any) -> tuple[object, PropertyUpdate]:
        """
        Validates a hooked property value before the widget changes.

        Properties read back from the PDF must be values the PDF can store, so
        reopening the PDF reports the same value. None is accepted only for
        clearable properties, such as `tooltip`, so a property that None can't
        remove from the PDF, such as a JavaScript action, never reads None
        while the PDF has a value. An empty tooltip clears the tooltip. Other
        values are checked by the property's rule in `PROPERTY_RULES`, which
        also gives the value to store, such as a color list as a tuple.
        Subclasses can validate their own properties and change how a value is
        stored.

        Args:
            name (str): The name of the property.
            value (Any): The proposed value of the property.

        Returns:
            tuple[object, PropertyUpdate]: The value to store on the widget and
                the hook and argument to queue.

        Raises:
            InvalidInputError: Raised when a property that can't be cleared
                is set to None, or a value is of the wrong type, which is also
                a `TypeError`, or when a value is out of range, not finite, or
                of the wrong length, which is also a `ValueError`. The error
                names the field and the property.
        """
        hook = self.SET_ATTR_TRIGGER_HOOK_MAP[name]
        subject = f"{field_label(self.name, self)} property '{name}'"
        if value is None:
            if name not in self.CLEARABLE_PROPERTIES:
                msg = f"{subject} cannot be None."
                raise InvalidInputTypeError(msg)
            if hook == "update_field_tooltip":
                return None, (hook, None)
            if hook in ("update_text_field_alignment", "update_text_field_max_length"):
                return None, (hook, None)

        checked = self.PROPERTY_RULES[name].check(value, subject)
        if hook == "update_field_tooltip" and checked == "":
            return None, (hook, None)
        return checked, property_update(hook, checked)

    def save_state(self) -> dict:
        """
        Returns a copy of the widget's attributes, queued hooks, and committed values.

        Returns:
            dict: The state to pass to `restore_state`.
        """
        return {
            **self.__dict__,
            "hooks_to_trigger": list(self.hooks_to_trigger),
            "_committed_values": dict(self._committed_values),
        }

    def restore_state(self, state: dict) -> None:
        """
        Restores attributes saved by `save_state` without queuing hooks.

        Args:
            state (dict): The state returned by `save_state`.
        """
        self.__dict__.clear()
        self.__dict__.update(state)

    def committed_value(self, name: str) -> Any:
        """
        Gets the value a property has in the PDF, before its queued changes.

        Args:
            name (str): The name of the property.

        Returns:
            Any: The value kept when the property was first assigned, or its
                current value when no change is queued.
        """
        return self._committed_values.get(name, self.__dict__.get(name))

    def clear_property_updates(self) -> None:
        """
        Clears queued hooks and committed values after hooks are applied.
        """
        self.hooks_to_trigger = []
        self._committed_values = {}

    def revert_property_updates(self) -> None:
        """
        Discards queued hooks and restores their properties' committed values.

        Values are restored without queuing hooks, so the widget again matches
        the PDF the hooks were not applied to. A dropdown also moves its
        selection back to its restored choices.
        """
        for name, value in self._committed_values.items():
            self.__dict__[name] = value
        self.clear_property_updates()

    def copy_unread_state(self, other: "Widget") -> None:
        """
        Copies the state that rebuilding a widget from the PDF would lose.

        A widget rebuilt from the PDF, such as after renaming, takes the value
        of the widget it replaces, since a value assigned without filling is not
        in the PDF yet. It also takes the hooked properties that are not read
        back from the PDF, such as JavaScript, and the settings in
        `LOCAL_SETTINGS` that were assigned on the widget. A value of None
        keeps the value read from the PDF. Nothing is copied through hooks, so
        no update is queued again.

        Args:
            other (Widget): The widget to copy the state from.
        """
        if other.__dict__.get("_value") is not None:
            self.__dict__["_value"] = other.__dict__["_value"]

        for name in (*self.SET_ATTR_TRIGGER_HOOK_MAP, *self.LOCAL_SETTINGS):
            if name not in self.READ_PROPERTIES and name in other.__dict__:
                self.__dict__[name] = other.__dict__[name]

    def check_property_supported(self, name: str) -> None:
        """
        Checks whether the widget type supports a property.

        Type-specific properties, such as `max_length` or `size`, are supported
        only by widget types that declare them in `TYPE_SPECIFIC_PROPERTIES`.
        Other attribute names are not checked.

        Args:
            name (str): The name of the property.

        Raises:
            InvalidInputError: Raised when the widget type does not support
                the property. It is also an `AttributeError`.
        """
        if (
            name in Widget._ALL_TYPE_SPECIFIC_PROPERTIES
            and name not in self.TYPE_SPECIFIC_PROPERTIES
        ):
            msg = f"{field_label(self.name, self)} does not support property '{name}'."
            raise InvalidInputAttributeError(msg)

    @property
    def name(self) -> str | None:
        """
        Get the name of the widget.

        Returns:
            str | None: The widget key, or None for an unnamed field with short keys.
        """
        return self._name

    @property
    def value(self) -> _Value | None:
        """
        Get the value of the widget.

        Returns:
            _Value | None: The value of the widget.
        """
        return self._value

    @value.setter
    def value(self, value: _Value | None) -> None:
        """
        Set the value of the widget.

        The value is checked by the widget's `value_rule`, as `check_value`
        describes. None puts back the value the PDF holds, as
        `assign_value` describes.

        Args:
            value (_Value | None): The value to set.

        Raises:
            InvalidInputError: If the value isn't allowed. The error names
                the field.
            InvalidOperationError: If the PDF is signed and the value isn't
                None, as `assign_value` describes.
        """
        self.assign_value(value)

    def assign_value(self, value: Any) -> None:
        """
        Assigns a value from the caller, as the `value` setter does.

        A value other than None is checked by `check_value`. None puts back
        the value the PDF holds, `held_value`, which
        cancels a value assigned but not filled yet, such as an image, so the
        widget again reads what reopening the PDF reads. A widget of a signed
        PDF accepts only None.

        Args:
            value (Any): The value from the caller.

        Raises:
            InvalidInputError: If the value isn't allowed. The error names
                the field.
            InvalidOperationError: If the widget is of a signed PDF and the
                value isn't None. It is also a `ValueError`. The error names
                the field.
        """
        if value is None:
            self.read_value(self.held_value)
        else:
            self.check_unsigned("value")
            self.apply_value(self.prepare_value(self.check_value(value)))

    @property
    def value_rule(self) -> ValueRule:
        """
        Get the rule for the values the widget can be filled with.

        It is made from the widget's current state, such as the options of a
        radio group, and also gives the widget's part of `PdfWrapper.schema`.

        Raises:
            NotImplementedError: This property must be implemented by subclasses.
        """
        raise NotImplementedError

    def check_value(self, value: Any) -> Any:
        """
        Checks a value from the caller before the widget is filled with it.

        The value, which isn't None, is checked by `value_rule`. None, which
        `fill()` skips and the `value` setter takes as the value the PDF
        holds, isn't checked, and neither are values read from the PDF, as
        `read_value` describes.

        Args:
            value (Any): The value from the caller, other than None.

        Returns:
            Any: The value.

        Raises:
            InvalidInputError: If the value isn't allowed, such as one of the
                wrong type, which is also a `TypeError`, or one out of range,
                which is also a `ValueError`. The error names the field.
        """
        return self.value_rule.check(value, field_label(self.name, self))

    def read_value(self, value: Any) -> None:
        """
        Gives the widget a value read from the PDF.

        It isn't checked by `value_rule`, since a PDF can hold values that
        filling doesn't accept, such as a text value longer than its field's
        maximum length, and opening it must not fail. It is recorded as the
        value the PDF holds, `held_value`.

        Args:
            value (Any): The value read from the PDF.
        """
        self.apply_value(self.prepare_value(value))
        self.held_value = self.__dict__["_value"]

    @property
    def held_value(self) -> _Value | None:
        """
        Get the value the PDF holds, which assigning None puts back.

        It is the value read from the PDF, or the one `fill()` wrote, or a
        dropdown's selection read back after new choices, which they record
        through the setter. A widget without one holds None, such as an image
        field or a field without a value.

        Returns:
            _Value | None: The value the PDF holds.
        """
        return self.__dict__.get("_pdf_held")

    @held_value.setter
    def held_value(self, value: _Value | None) -> None:
        """
        Records the value the PDF holds.

        Args:
            value (_Value | None): The value the PDF holds.
        """
        self.__dict__["_pdf_held"] = value

    def prepare_fill(self, value: object) -> Callable[[], None]:
        """
        Prepares a value for `PdfWrapper.fill` without changing the widget.

        The wrapper waits until all fields pass validation before it calls
        the returned function to apply the prepared value to this widget.

        Args:
            value (object): The value supplied for the field, other than None.

        Returns:
            Callable[[], None]: A function that applies the prepared value and
                any related changes, such as new dropdown choices.

        Raises:
            InvalidInputError: If the widget rejects the value, such as a
                selection outside the current options.
        """
        update = self.prepare_value(self.check_value(value))
        return partial(self.apply_value, update)

    def validate_current_value(self) -> None:
        """
        Checks the value of a field that `PdfWrapper.fill` leaves unchanged.

        The widget prepares its current value without applying it, so a
        retained selection is checked against the current options.

        Raises:
            InvalidInputError: If the widget rejects its current value, such
                as a dropdown index that no longer exists.
        """
        self.prepare_value(self.value)

    def prepare_value(self, value: _Value | None) -> PreparedValue[_Value]:
        """
        Prepares a value for assignment without changing the widget.

        The base implementation retains the supplied value. Subclasses can
        validate or normalize it and stage related attribute changes here.

        Args:
            value (_Value | None): The proposed value of the widget.

        Returns:
            PreparedValue: The value to apply after preparation succeeds.
        """
        return PreparedValue(value)

    def apply_value(self, update: PreparedValue[_Value]) -> None:
        """
        Applies a previously prepared value to the widget.

        This method stores the value without repeating validation. Subclasses
        can apply related attribute changes through their existing hooks.

        Args:
            update (PreparedValue): The prepared widget value to store.
        """
        self._value = update.value

    @property
    def schema_definition(self) -> dict:
        """
        Get the schema definition of the widget.

        It is the JSON Schema of the widget's `value_rule`, which also
        accepts null, since None leaves the value as it is, with the tooltip
        as its description when the widget has one.

        Returns:
            dict: The schema definition of the widget.
        """
        return {
            **nullable(self.value_rule.json_schema()),
            **self.schema_description,
        }

    @property
    def schema_description(self) -> dict:
        """
        Get the description that the widget's schema definition has.

        Returns:
            dict: The tooltip as a JSON Schema `description`, or nothing when
                the widget has none.
        """
        result = {}

        if self.tooltip is not None:
            result["description"] = self.tooltip

        return result

    @property
    def sample_value(self) -> Any:
        """
        Get a sample value for the widget.

        Raises:
            NotImplementedError: This method must be implemented by subclasses.
        """
        raise NotImplementedError
