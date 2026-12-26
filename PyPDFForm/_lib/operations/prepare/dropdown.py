"""
The builder of dropdowns, `DropdownWidget`, which extends `TextWidget` to
draw a `DropdownField` as a choice field.
"""

from ...model.widgets.dropdown import DropdownOption
from .text import TextWidget


class DropdownWidget(TextWidget):
    """
    Represents a dropdown widget in a PDF form.

    Inherits from the base TextWidget class and replaces text-field creation with
    ReportLab's choice-field path. The first option's export value is used as the
    initial value.

    Attributes:
        NONE_DEFAULTS (list): A list of parameters that default to None.
        ACRO_FORM_FUNC (str): The name of the AcroForm function to use for
            creating the dropdown.
    """

    NONE_DEFAULTS = []
    ACRO_FORM_FUNC = "_textfield"

    def __init__(
        self,
        name: str,
        page_number: int,
        x: float,
        y: float,
        **kwargs,
    ) -> None:
        """
        Initializes a DropdownWidget object.

        The text field parameter set is reused except `max_length`, and the
        required `options` parameter is added before the widget is configured as
        a choice field.

        Args:
            name (str): Name of the widget.
            page_number (int): Page number of the widget.
            x (float): X coordinate of the widget.
            y (float): Y coordinate of the widget.
            **kwargs: Additional keyword arguments.
        """
        # Override the inherited USER_PARAMS for this instance.
        # pylint: disable-next=invalid-name
        self.USER_PARAMS = super().USER_PARAMS[:-1] + [
            ("options", "options"),
        ]
        super().__init__(name, page_number, x, y, **kwargs)
        self.acro_form_params["wkind"] = "choice"
        # ReportLab fails on an empty string value; a one-item list selects the
        # option by its export value, including an empty one.
        self.acro_form_params["value"] = [
            DropdownOption.from_choice(self.acro_form_params["options"][0]).export
        ]
