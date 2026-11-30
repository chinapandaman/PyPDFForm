# Fill PDF forms

PyPDFForm fills PDF forms from a mapping of field names to values. The library accepts this mapping as a Python dictionary. The CLI `fill` command accepts a YAML or JSON file or a set of field options.

Most fields use flat, non-nested values. Image and signature fields can also use nested CLI objects when you need per-field options such as `preserve_aspect_ratio`.

Filled forms stay editable by default. Pass `readonly=True` to the library's `fill` method, or add `--readonly` to the CLI `fill` command, to prevent further edits to the filled fields.

## CLI input methods

The `fill` command can read field values from a YAML or JSON file supplied with `--file` / `-f`:

=== "data.yaml"
    ```yaml
    test: test_1
    check: true
    test_2: test_2
    check_2: false
    test_3: test_3
    check_3: true
    ```
=== "Command"
    ```shell
    pypdfform fill sample_template.pdf -f data.yaml -o output.pdf
    ```

Alternatively, pass the mapping directly by using each field name as an option:

```shell
pypdfform fill sample_template.pdf \
    --test test_1 \
    --check true \
    --test_2 test_2 \
    --check_2 false \
    --test_3 test_3 \
    --check_3 true \
    -o output.pdf
```

When `--file` and field options are supplied together, `--file` takes precedence.

## Fill text field and checkbox

Fill a text field with a string, or with an integer or float, which is written as its text. Fill a checkbox with `True` or `False`. The following example fills [this PDF](pdfs/sample_template.pdf):

=== "Library"
    ```python
    from PyPDFForm import PdfWrapper

    filled = PdfWrapper("sample_template.pdf").fill(
        {
            "test": "test_1",
            "check": True,
            "test_2": "test_2",
            "check_2": False,
            "test_3": "test_3",
            "check_3": True,
        },
        readonly=False,  # optional, set to True to make the filled PDF form read-only
    )

    filled.write("output.pdf")
    ```
=== "CLI"
    === "data.yaml"
        ```yaml
        test: test_1
        check: true
        test_2: test_2
        check_2: false
        test_3: test_3
        check_3: true
        ```
    === "Command"
        ```shell
        pypdfform fill sample_template.pdf -f data.yaml -o output.pdf
        ```

## Values each field accepts

Each value is checked before anything is filled, so a batch with one wrong value fills nothing:

| Field | Accepts | Rejected, for example |
| --- | --- | --- |
| Text field | A string, or a finite integer or float. With a maximum length, the text can't be longer, and a number must be an integer, so give a float as a string. | `True`, `b"text"`, `["a"]`, `float("nan")` |
| Checkbox | `True` or `False` | `1`, `0`, `"yes"` |
| Radio button group | The index of an option, an `int` | `1.0`, `"1"`, `True` |
| Dropdown | The index of an option, or a string | `1.0`, `True` |
| Signature or image field | A file path, an open binary file object, or bytes | `5`, a file opened in text mode |

`None`, or `null` in the CLI, leaves a field as it is. Assigning `None` to a field's `value`, as in `pdf.widgets["test"].value = None`, puts back the value the PDF holds, which cancels a value assigned but not filled yet, and the dropdown options that string values added since its choices were last assigned. A value of the wrong type raises an [`InvalidInputError`](basic.md#handle-errors) that is also a `TypeError`, and a text value longer than the field's maximum length one that is also a `ValueError`. The error names the field, such as `Checkbox field 'check' value must be True or False, not int.` Values that a PDF already holds aren't checked, so a PDF whose text is longer than its field's maximum length still opens and fills.

!!! note
    Earlier versions accepted other values: a checkbox was checked by any value that Python treats as true, such as `1` or `"yes"`, and a text field longer than its maximum length kept the whole value. Convert such values first, for example with `bool(value)` for a checkbox.

The [generated JSON schema](inspect.md#generate-a-json-schema-that-describes-a-pdf-form) is made from the same rules, and the CLI validates fill data against it.

## Fill radio button group

A radio button group is a collection of radio buttons sharing the same name on a PDF form. A radio button field with only one button is a group with one option, so fill it with `0`, not `True`.

Fill each radio button group with the zero-based index of the option to select. The index must satisfy the [choice-index bounds](#choice-index-validation). An option that the PDF gives no selected appearance can't be selected: filling it raises an [`UnsupportedFeatureError`](basic.md#handle-errors), which is also a `ValueError`, and nothing is changed. The [generated JSON schema](inspect.md#generate-a-json-schema-that-describes-a-pdf-form) leaves such an option out, so the CLI rejects its index as invalid input. For example, to fill [this PDF](pdfs/sample_template_with_radio_button.pdf):

=== "Library"
    ```python
    from PyPDFForm import PdfWrapper

    filled = PdfWrapper("sample_template_with_radio_button.pdf").fill(
        {
            "radio_1": 0,
            "radio_2": 1,
            "radio_3": 2,
        },
        readonly=False,  # optional, set to True to make the filled PDF form read-only
    )

    filled.write("output.pdf")
    ```
=== "CLI"
    === "data.yaml"
        ```yaml
        radio_1: 0
        radio_2: 1
        radio_3: 2
        ```
    === "Command"
        ```shell
        pypdfform fill sample_template_with_radio_button.pdf -f data.yaml -o output.pdf
        ```

## Fill dropdown field

A dropdown can be filled with either the zero-based option index or the option text. For example, to fill [this PDF](pdfs/sample_template_with_dropdown.pdf):

=== "Library"
    === "Using Option Index"
        ```python
        from PyPDFForm import PdfWrapper

        filled = PdfWrapper("sample_template_with_dropdown.pdf").fill(
            {"dropdown_1": 1},
            readonly=False,  # optional, set to True to make the filled PDF form read-only
        )

        filled.write("output.pdf")
        ```
    === "Using String Value"
        You can also specify a dropdown option by its `string` value, which can be either its displayed text or its [export value](prepare.md#create-a-dropdown-field):

        ```python
        from PyPDFForm import PdfWrapper

        filled = PdfWrapper("sample_template_with_dropdown.pdf").fill(
            {"dropdown_1": "bar"},
            readonly=False,  # optional, set to True to make the filled PDF form read-only
        )

        filled.write("output.pdf")
        ```
=== "CLI"
    === "data.yaml"
        ```yaml
        dropdown_1: 1
        ```
    === "string_value.yaml"
        ```yaml
        dropdown_1: bar
        ```
    === "Command"
        ```shell
        pypdfform fill sample_template_with_dropdown.pdf -f data.yaml -o output.pdf
        ```

???+ note
    If you fill a dropdown field with a `string` value that is not one of its existing options, the new value is added as the last option in the dropdown and automatically selected.

If a `string` value matches more than one different option, for example two options with the same displayed text but different export values, it is rejected with an [`InvalidInputError`](basic.md#handle-errors), which is also a `ValueError`, and nothing is changed. Use the option index instead. The [generated JSON schema](inspect.md#generate-a-json-schema-that-describes-a-pdf-form) rejects these values too.

### Choice-index validation

Dropdown and radio indices must satisfy `0 <= index < option_count`: zero selects the first option, and `option_count - 1` selects the last. Negative indices and indices equal to or greater than the option count are rejected. A field with no options rejects every integer index. An empty dropdown can still accept a string, which adds and selects a new option.

The [generated JSON schema](inspect.md#generate-a-json-schema-that-describes-a-pdf-form) enforces these integer bounds, and the CLI validates fill data against that schema. In the Python API, an out-of-range integer passed to `fill()` or assigned to `pdf.widgets[name].value` raises an `InvalidInputError`, which is also a `ValueError`.

`fill()` checks both supplied and retained selections before applying values or pending field updates. If an index is invalid, existing widget values, queued updates, and PDF data remain unchanged. [Changing a dropdown's choices](style.md#change-dropdown-field-choices) keeps or clears its selection, so it never leaves an index out of range. If filling fails later, for example because an image can't be read, the widget values and PDF data are restored before the error is raised.

An image that can't be read, such as a path that doesn't exist, data that isn't an image, or a truncated image, raises an [`InvalidInputError`](basic.md#handle-errors) that names the field and is also the error that reading it raised, such as `FileNotFoundError`. The CLI reports it as invalid input.

## Fill signature field

A signature field can be filled with a handwritten signature image.

Filling draws the signature image on top of the page content and removes the field.

The examples below use [this PDF](pdfs/sample_template_with_signature.pdf) and [this signature image](https://github.com/chinapandaman/PyPDFForm/raw/master/image_samples/sample_signature.png):

=== "Library"
    === "File Path"
        ```python
        from PyPDFForm import PdfWrapper

        signed = PdfWrapper("sample_template_with_signature.pdf").fill(
            {"signature": "sample_signature.png"},
            readonly=False,  # optional, set to True to make the filled PDF form read-only
        )

        signed.write("output.pdf")
        ```
    === "Open File Object"
        ```python
        from PyPDFForm import PdfWrapper

        with open("sample_signature.png", "rb+") as sig:
            signed = PdfWrapper("sample_template_with_signature.pdf").fill(
                {"signature": sig},
                readonly=False,  # optional, set to True to make the filled PDF form read-only
            )

        signed.write("output.pdf")
        ```
    === "Bytes File Stream"
        ```python
        from PyPDFForm import PdfWrapper

        with open("sample_signature.png", "rb+") as sig:
            signed = PdfWrapper("sample_template_with_signature.pdf").fill(
                {"signature": sig.read()},
                readonly=False,  # optional, set to True to make the filled PDF form read-only
            )

        signed.write("output.pdf")
        ```
    === "Aspect Ratio"
        By default, PyPDFForm preserves a signature image's aspect ratio. To stretch the image to the field bounds, set the `preserve_aspect_ratio` property, which takes `True` or `False`, to `False` on the signature field:

        ```python
        from PyPDFForm import PdfWrapper

        pdf = PdfWrapper("sample_template_with_signature.pdf")
        pdf.widgets["signature"].preserve_aspect_ratio = False
        pdf.fill(
            {"signature": "sample_signature.png"},
        )

        pdf.write("output.pdf")
        ```
=== "CLI"
    === "data.yaml"
        ```yaml
        signature: sample_signature.png
        ```
    === "aspect_ratio.yaml"
        ```yaml
        signature:
          path: sample_signature.png
          preserve_aspect_ratio: false
        ```
    === "Command"
        ```shell
        pypdfform fill sample_template_with_signature.pdf -f data.yaml -o output.pdf
        ```

## Fill image field

An image field accepts the same input types as a signature field: a file path, an open file object, or a bytes stream.

Just like a signature field, an image field is filled by drawing the image on top of the page content and removing the field.

The examples below use [this PDF](pdfs/sample_template_with_image_field.pdf) and [this image](https://github.com/chinapandaman/PyPDFForm/raw/master/image_samples/sample_image.jpg):

=== "Library"
    === "File Path"
        ```python
        from PyPDFForm import PdfWrapper

        filled = PdfWrapper("sample_template_with_image_field.pdf").fill(
            {"image_1": "sample_image.jpg"},
            readonly=False,  # optional, set to True to make the filled PDF form read-only
        )

        filled.write("output.pdf")
        ```
    === "Open File Object"
        ```python
        from PyPDFForm import PdfWrapper

        with open("sample_image.jpg", "rb+") as img:
            filled = PdfWrapper("sample_template_with_image_field.pdf").fill(
                {"image_1": img},
                readonly=False,  # optional, set to True to make the filled PDF form read-only
            )

        filled.write("output.pdf")
        ```
    === "Bytes File Stream"
        ```python
        from PyPDFForm import PdfWrapper

        with open("sample_image.jpg", "rb+") as img:
            filled = PdfWrapper("sample_template_with_image_field.pdf").fill(
                {"image_1": img.read()},
                readonly=False,  # optional, set to True to make the filled PDF form read-only
            )

        filled.write("output.pdf")
        ```
    === "Aspect Ratio"
        Unlike signature fields, image fields are stretched to the field bounds by default. To preserve the original image aspect ratio, set the `preserve_aspect_ratio` property to `True` on the image field:

        ```python
        from PyPDFForm import PdfWrapper

        pdf = PdfWrapper("sample_template_with_image_field.pdf")
        pdf.widgets["image_1"].preserve_aspect_ratio = True
        pdf.fill(
            {"image_1": "sample_image.jpg"},
        )

        pdf.write("output.pdf")
        ```
=== "CLI"
    === "data.yaml"
        ```yaml
        image_1: sample_image.jpg
        ```
    === "aspect_ratio.yaml"
        ```yaml
        image_1:
          path: sample_image.jpg
          preserve_aspect_ratio: true
        ```
    === "Command"
        ```shell
        pypdfform fill sample_template_with_image_field.pdf -f data.yaml -o output.pdf
        ```
