"""
Contains the RawText class, which represents a text element
that can be drawn directly onto a PDF page without relying on existing form fields.
"""

from ...backends.reportlab.fonts import check_font_name
from ...core.constants import DEFAULT_FONT, DEFAULT_FONT_COLOR, DEFAULT_FONT_SIZE
from ...core.errors import InvalidInputValueError
from ...core.rules.arguments import Arguments
from ...core.rules.properties import Integer, Number, String
from ...core.rules.sequences import FONT_RULES
from ..widgets.text import Text


class RawText(Arguments):
    """
    Represents a text object intended for direct drawing onto a specific page
    of a PDF document at specified coordinates.

    This class encapsulates all necessary information (text content, position,
    font, size, and color) to render text on a PDF page outside of traditional
    form fields.
    """

    ARGUMENT_RULES = {
        "text": String(),
        "page_number": Integer(minimum=1),
        "x": Number(),
        "y": Number(),
        **FONT_RULES,
    }

    def __init__(
        self,
        text: str,
        page_number: int,
        x: float,
        y: float,
        font: str = DEFAULT_FONT,
        font_size: float = DEFAULT_FONT_SIZE,
        font_color: tuple = DEFAULT_FONT_COLOR,
    ) -> None:
        """
        Initializes a raw text object for drawing.

        Args:
            text: The string content of the text to be drawn.
            page_number: The 1-based index of the page where the text should be drawn.
            x: The x-coordinate (horizontal position) of the text.
            y: The y-coordinate (vertical position) of the text.
            font: The name of the font to use for the text (defaults to DEFAULT_FONT).
            font_size: The size of the font (defaults to DEFAULT_FONT_SIZE).
            font_color: The color of the text as an RGB tuple (0-1 for each channel).
        """
        super().__init__()

        self.text = text
        self.page_number = page_number
        self.x = x
        self.y = y
        self.font = font
        self.font_size = font_size
        self.font_color = font_color

    @property
    def to_draw(self) -> dict:
        """
        Converts the raw text object to a dict ready for drawing.

        Returns:
            A dictionary containing the page number, object type, an initialized Text widget,
            and the coordinates expected by the watermark drawing helpers.
        """
        widget = Text("new", self.text)
        widget.font = self.font
        widget.font_size = self.font_size
        widget.font_color = self.font_color

        return {
            "page_number": self.page_number,
            "type": "text",
            "widget": widget,
            "x": self.x,
            "y": self.y,
        }

    def check_font(self, index: int, font_mapping: dict) -> None:
        """
        Checks that the text can be drawn with its font.

        The font is a font registered with the wrapper, which `font_mapping`
        maps to the name it is drawn with, or a standard PDF font, such as
        `Helvetica` or `Courier-Bold`.

        Args:
            index (int): The position of the text among the elements given to
                `draw`.
            font_mapping (dict): The names registered fonts are drawn with,
                by their registered names.

        Raises:
            InvalidInputError: If the font is neither. It is also a
                `ValueError`.
        """
        try:
            check_font_name(font_mapping.get(self.font, self.font))
        except KeyError as error:
            msg = (
                f"{self.describe(index)} argument 'font' must be a registered "
                f"font or a standard PDF font, such as 'Helvetica', not {self.font!r}."
            )
            raise InvalidInputValueError(msg) from error
