# Inspect form field data

Once a PDF form is prepared, PyPDFForm can help you inspect its fields to determine the data needed to fill it. Several inspection methods are available to choose from.

This section of the documentation uses [this PDF](pdfs/sample_template.pdf) as an example.

The CLI examples pipe JSON output through `jq -S` for sorted, readable output.

Without full names, the CLI leaves fields that have no name out of `inspect schema`, `inspect data`, and `inspect sample`, and `pypdfform fill` can't fill them. To include and fill such a field, use [full names](basic.md#use-full-name-for-pdf-form-fields), which give it the empty name `""`.

## Generate a JSON schema that describes a PDF form

PyPDFForm can describe the data needed to fill a PDF form as a JSON schema:

=== "Library"
    ```python
    import json
    from PyPDFForm import PdfWrapper

    pdf_form_schema = PdfWrapper("sample_template.pdf").schema

    print(json.dumps(pdf_form_schema, indent=4, sort_keys=True))
    ```
=== "CLI"
    ```shell
    pypdfform inspect schema sample_template.pdf | jq -S
    ```
=== "Output"
    ```json
    {
        "additionalProperties": false,
        "properties": {
            "check": {
                "type": [
                    "boolean",
                    "null"
                ]
            },
            "check_2": {
                "type": [
                    "boolean",
                    "null"
                ]
            },
            "check_3": {
                "type": [
                    "boolean",
                    "null"
                ]
            },
            "test": {
                "type": [
                    "string",
                    "number",
                    "null"
                ]
            },
            "test_2": {
                "type": [
                    "string",
                    "number",
                    "null"
                ]
            },
            "test_3": {
                "type": [
                    "string",
                    "number",
                    "null"
                ]
            }
        },
        "type": "object"
    }
    ```

In this example, `sample_template.pdf` contains three text fields (`test`, `test_2`, and `test_3`), which take a string or a number, and three checkboxes (`check`, `check_2`, and `check_3`) of type `boolean`. Every field also takes `null`, which leaves it as it is.

You can use this JSON schema to check the data for filling a PDF form. The schema follows the same rules as `fill()`, with the exceptions below, and the CLI checks fill data against it:

* A text field with a maximum length takes a string or an integer with at most that many characters.
* A radio button group or dropdown takes an [index of an option](fill.md#option-indices). Radio options that [can't be selected](fill.md#fill-radio-button-group) are left out.
* A dropdown also takes a string, but not one that matches several different options.

The schema accepts a few values that `fill()` rejects:

* **NaN and infinity**, such as `float("nan")`, in a text field without a maximum length. The CLI rejects them too.
* **Integers too large for a float**, such as `10**400`, in a text field. The CLI rejects them too. Give them as a string instead.
* **Whole numbers with a decimal point**, such as `1.0`, where an integer is needed. The CLI accepts them and reads `1.0` as `1`.

A signature or image field takes a path to a file, since JSON has no file objects or bytes. For a signature field, the path names a digital ID, unless the CLI entry sets [`draw_on_page`](fill.md#draw-a-signature-image).

See [the values each field accepts](fill.md#values-each-field-accepts) for the full rules, and [what happens when a value is rejected](fill.md#when-a-value-is-rejected).

## Inspect PDF form data

To inspect the current values in a filled PDF form, use the `.data` attribute. For example, the following snippet inspects the values in [this PDF](pdfs/sample_template_filled.pdf):

=== "Library"
    ```python
    import json
    from PyPDFForm import PdfWrapper

    current_data = PdfWrapper("sample_template_filled.pdf").data

    print(json.dumps(current_data, indent=4, sort_keys=True))
    ```
=== "CLI"
    ```shell
    pypdfform inspect data sample_template_filled.pdf | jq -S
    ```
=== "Output"
    ```json
    {
        "check": true,
        "check_2": true,
        "check_3": true,
        "test": "test",
        "test_2": "test2",
        "test_3": "test3"
    }
    ```

If a text field's value cannot be decoded or has an unsupported type, such as an array or a boolean, the widget's `.value` and its entry in `.data` are `None`. The CLI prints `null` for that field.

PyPDFForm doesn't read the image or signature that a signature or image field shows, so its entry in `.data` is `None`, also after you [sign](fill.md#sign-with-a-digital-id) or fill it. To see whether a field is signed and the signature is valid, use a [signature validator](fill.md#check-the-signature).

## Generate sample data

PyPDFForm can also generate sample fill data for a PDF form:

* Dropdowns use their last option, and radio groups use the last option that can be selected.
* A signature field's sample is a path to a digital ID, `sample_digital_id.p12` in your `Downloads` folder. An image field's, or a signature field's with [`draw_on_page`](fill.md#draw-a-signature-image), is `sample_image.jpg` there. PyPDFForm doesn't create these files, so replace them with your own before filling.
* Fields without a usable sample value, including dropdowns and radio groups with no options, are omitted so the generated data remains valid against the form's schema. Fields that are already signed are omitted too.

For example:

=== "Library"
    ```python
    import json
    from PyPDFForm import PdfWrapper

    sample_data = PdfWrapper("sample_template.pdf").sample_data

    print(json.dumps(sample_data, indent=4, sort_keys=True))
    ```
=== "CLI"
    ```shell
    pypdfform inspect sample sample_template.pdf | jq -S
    ```
=== "Output"
    ```json
    {
        "check": true,
        "check_2": true,
        "check_3": true,
        "test": "test",
        "test_2": "test_2",
        "test_3": "test_3"
    }
    ```
