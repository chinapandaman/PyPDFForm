"""
The `RadioGroup` class, which describes a group of radio buttons to create,
such as their coordinates and shape.
"""

from dataclasses import dataclass

from ...core.constants import REQUIRED_FIELD_ARGUMENTS
from ...core.errors import InvalidInputValueError
from ...core.rules.properties import OneOf
from ...core.rules.sequences import Numbers
from ..widgets.radio import Radio
from .checkbox import CheckBoxField


@dataclass
class RadioGroup(CheckBoxField):
    """
    Represents a group of radio buttons in a PDF document.

    This dataclass extends the `CheckBoxField` base class and defines the specific
    attributes that can be configured for a radio button group. Unlike a single
    checkbox, a radio group allows for multiple positions (x, y coordinates)
    where individual radio buttons can be placed, but only one can be selected.

    Attributes:
        x (list[float]): A list of x-coordinates for each radio button in the
            group, at least two.
        y (list[float]): A list of y-coordinates for each radio button in the
            group, one for each x-coordinate.
        shape (str | None): The shape of the radio button. Valid values are
            "circle" or "square". Defaults to None, which typically means a default circle shape.
    """

    MIDDLEWARE = Radio
    ARGUMENT_RULES = {
        **CheckBoxField.ARGUMENT_RULES,
        "x": Numbers(min_items=2),
        "y": Numbers(min_items=2),
        "shape": OneOf("circle", "square"),
    }
    NULLABLE_ARGUMENTS = frozenset(ARGUMENT_RULES) - REQUIRED_FIELD_ARGUMENTS

    x: list[float]
    y: list[float]
    shape: str | None = None

    def check_combination(self, subject: str) -> None:
        """
        Checks that the radio group has one `y` for each `x`.

        JSON Schema can't compare the lengths of two arrays, so the CLI's
        schema doesn't check this, and the CLI reports this error after
        validating its input.

        Args:
            subject (str): What the radio group is, for errors.

        Raises:
            InvalidInputError: If `x` and `y` have different lengths. It is
                also a `ValueError`.
        """
        if len(self.x) != len(self.y):
            msg = (
                f"{subject} arguments 'x' and 'y' must have the same number of "
                f"items, not {len(self.x)} and {len(self.y)}."
            )
            raise InvalidInputValueError(msg)
