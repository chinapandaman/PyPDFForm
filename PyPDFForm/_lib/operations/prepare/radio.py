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
        ACRO_FORM_FUNC (str): The name of the AcroForm function to use for
            creating the radio button, set to "radio".
    """

    ACRO_FORM_FUNC = "radio"

    def __init__(
        self,
        name: str,
        page_number: int,
        x: list[float],
        y: list[float],
        **kwargs,
    ) -> None:
        """
        Initializes a RadioWidget object.

        The `shape` parameter is added to the checkbox parameter mapping before
        common widget initialization so ReportLab can render each button with the
        requested shape.

        Args:
            name (str): Name of the widget.
            page_number (int): Page number of the widget.
            x (list[float]): List of X coordinates for each radio button.
            y (list[float]): List of Y coordinates for each radio button.
            **kwargs: Additional keyword arguments.
        """
        self.USER_PARAMS.append(("shape", "shape"))
        super().__init__(name, page_number, x, y, **kwargs)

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
