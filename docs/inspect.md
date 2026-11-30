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

You can use the PyPDFForm-generated JSON schema to validate the data used for filling a PDF form. The schema is made from the same rules that `fill()` checks values with, so data it accepts can be filled, and the CLI validates fill data against it.

A text field with a maximum length takes a string of at most that many characters, or an integer with at most that many characters. For dropdowns and radio groups, the schema restricts integer selections to `0 <= index < option_count`, and leaves out radio options that [can't be selected](fill.md#fill-radio-button-group). Fields with no options reject every integer index; dropdowns still accept strings to add an option. Dropdowns reject strings that match more than one different option. See [choice-index validation](fill.md#choice-index-validation) for runtime rejection behavior.

`fill()` also rejects numbers that aren't finite, such as `float("nan")`, which JSON Schema can't express. The CLI rejects them too.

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

## Generate sample data

PyPDFForm can also generate sample fill data for a PDF form. Dropdowns and radio groups use the last valid option index, which for a radio group is the last option that can be selected. Fields without a usable sample value, including dropdowns and radio groups with no options, are omitted so the generated data remains valid against the form's schema.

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
