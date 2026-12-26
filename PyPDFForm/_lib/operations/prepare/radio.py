"""
The builder of radio groups, `RadioWidget`, which extends `CheckBoxWidget`
to draw one radio button for each option of a `RadioGroup`.
"""

from .checkbox import CheckBoxWidget


class RadioWidget(CheckBoxWidget):
    """
    Represents a radio button widget in a PDF form.

    This class inherits from the CheckBoxWidget and is designed for handling
    radio button fields in PDF forms. Radio buttons allow the user to select
    only one option from a predefined set of choices.

    Attributes:
        USER_PARAMS (list): The checkbox parameters plus `shape`, which
            ReportLab draws each button with. It is a list of its own, so
            creating a radio group leaves `CheckBoxWidget.USER_PARAMS`
            unchanged.
        ACRO_FORM_FUNC (str): The name of the AcroForm function to use for
            creating the radio button, set to "radio".
    """

    USER_PARAMS = [*CheckBoxWidget.USER_PARAMS, ("shape", "shape")]
    ACRO_FORM_FUNC = "radio"

    def field_parameters(self) -> list[dict]:
        """Give each option its position and zero-based export value."""
        return [
            {
                **self.acro_form_params,
                "x": x,
                "y": self.acro_form_params["y"][i],
                "value": str(i),
            }
            for i, x in enumerate(self.acro_form_params["x"])
        ]
