"""
Module representing an image widget.

This module defines the Image class, which is a subclass of the
Signature class. It represents an image form field in a PDF document,
allowing users to add images to the form.
"""

from .signature import Signature


class Image(Signature):
    """
    Represents an image widget.

    The Image class provides a concrete implementation for
    image form fields. It inherits from the Signature class and
    sets the preserve_aspect_ratio attribute to False by default.

    Filling an image field keeps the field and shows the image in it, so the
    field can be filled again. With the `draw_on_page` setting, filling draws
    the image on the page and removes the field instead, as for a signature
    field with `draw_on_page`. An image field never signs the PDF, and its
    `draw_on_page` can change while it has an image. Like
    `preserve_aspect_ratio`, the setting exists only on the widget, is kept
    when the widget is rebuilt, such as after renaming, and takes True or
    False. Widget types other than image and signature fields don't support it.
    """

    preserve_aspect_ratio: bool = False
    draw_on_page: bool = False

    @property
    def signs_digitally(self) -> None:
        """
        Tells that filling an image field never signs the PDF.

        Returns:
            None: Always, as `Signature.signs_digitally` describes.
        """
        return None
