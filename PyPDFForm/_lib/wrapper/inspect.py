"""
Read the schema, data and sample data of a `PdfWrapper`, as the Inspect form
field data page describes.
"""

from __future__ import annotations

from ..operations.inspect import get_signed_keys
from .core import WrapperCore


class InspectMethods(WrapperCore):
    """The properties that read a form's schema, data and sample data."""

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
        Fields that hold a signature are omitted too, since their signature
        is final.

        Returns:
            dict: A dictionary containing sample data for the PDF form.
        """

        # only a signed PDF has fields that hold a signature, so other PDFs
        # aren't read again, and nor is a signed one until its sample is read.
        # The widgets were built from the stream as loaded, which is decrypted
        # and shares each inline field with its copy in /Fields, so the keys
        # come from it, not from the bytes as they were opened
        signed = (
            get_signed_keys(self._stream, self._full_widget_keys)
            if self._signed_pdf is not None
            else set()
        )
        return {
            key: sample
            for key, widget in self.widgets.items()
            if key not in signed and (sample := widget.sample_value) is not None
        }
