# Fill PDF forms

PyPDFForm fills PDF forms from a mapping of field names to values. The library accepts this mapping as a Python dictionary. The CLI `fill` command accepts a YAML or JSON file or a set of field options.

Most fields use flat, non-nested values. Image and signature fields can also use nested CLI objects when you need per-field options such as `preserve_aspect_ratio` or an image field's `draw_on_page`.

Filled forms stay editable by default. Pass `readonly=True` to the library's `fill` method, or add `--readonly` to the CLI `fill` command, to prevent further edits to the filled fields.

## Values each field accepts

Every value is checked before any field is filled. If one value is wrong, no field is filled.

This table shows Python values:

| Field | Accepts in Python | Rejected, for example |
| --- | --- | --- |
| Text field | A string, an integer, or a float that isn't NaN or infinity | `True`, `b"text"`, `["a"]`, `float("nan")`, `10**400` |
| Text field with a maximum length | A string or an integer that fits in the maximum length. Write a float as a string. | `1.0`, `1.5`, a string that is too long |
| Checkbox | `True` or `False` | `1`, `0`, `"yes"` |
| Radio button group | The [index of an option](#option-indices) | `1.0`, `"1"`, `True` |
| Dropdown | The [index of an option](#option-indices), or a string | `1.0`, `True` |
| Signature or image field | A file path, an open binary file object, or bytes | `5`, a file opened in text mode |

An integer that is too large for a float, such as `10**400`, is rejected in every text field. Give it as a string instead, if it fits the field's maximum length.

The CLI follows the same rules, with one difference: a fill value can be a whole number with a decimal point, such as `1.0`, where an integer is needed. For example, `1.0` selects option `1` of a radio button group or dropdown, and fills a text field that has a maximum length with `1`.

`None`, or `null` in the CLI, leaves a field as it is.

In the library, you can also assign `None` to a field's `value`, as in `pdf.widgets["test"].value = None`. This brings back the value in the PDF:

* A value you assigned but haven't filled yet is canceled.
* Dropdown options you added by assigning a string to `value` are removed. They stay if they were already written to the PDF, for example by `fill()` or `read()`, or if you assigned the dropdown's choices after adding them.

Values already in a PDF aren't checked. For example, a PDF whose text is longer than its field's maximum length still opens and fills.

The [generated JSON schema](inspect.md#generate-a-json-schema-that-describes-a-pdf-form) follows the same rules, with a few exceptions listed there. The CLI checks fill data against it.

???+ note
    Earlier versions accepted other values. Any value that Python treats as true, such as `1` or `"yes"`, checked a checkbox, and a text field kept text longer than its maximum length. Convert such values first, for example with `bool(value)` for a checkbox.

### Option indices

An index is the position of an option, counting from `0`. For example, a radio button group or dropdown with three options accepts `0`, `1`, and `2`.

* Any other index is rejected, including a negative one.
* A field with no options rejects every index. A dropdown with no options still accepts a string, which adds and selects a new option.
* [Changing a dropdown's choices](style.md#change-dropdown-field-choices) keeps or clears its selection, so the selected index is always valid.

### When a value is rejected

A rejected value raises an [`InvalidInputError`](basic.md#handle-errors) that names the field, such as `Checkbox field 'check' value must be True or False, not int.` The same error can also be caught as another type:

| Problem | Can also be caught as |
| --- | --- |
| A value of the wrong type | `TypeError` |
| An index out of range, text or an integer that is too long, or a number that is NaN, infinity, or too large for a float | `ValueError` |
| An image that can't be read, such as a path that doesn't exist, data that isn't an image, or a truncated image | The error from reading it, such as `FileNotFoundError` |

Assigning a wrong value to `pdf.widgets[name].value` raises the same errors. An image is the exception: it is only read when it is filled. The CLI reports all of these problems as invalid input.

`fill()` checks the values you pass and the options that are already selected. If one is wrong, field values, pending updates, and the PDF stay as they were. If filling fails later, for example because an image can't be read, field values and the PDF are put back to how they were.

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

Fill a text field with a string or a number. A number is written as text. Fill a checkbox with `True` or `False`. The following example fills [this PDF](pdfs/sample_template.pdf):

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

## Fill radio button group

A radio button group is a collection of radio buttons sharing the same name on a PDF form. A radio button field with only one button is a group with one option, so fill it with `0`, not `True`.

Fill each radio button group with the [index](#option-indices) of the option to select. For example, to fill [this PDF](pdfs/sample_template_with_radio_button.pdf):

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

Some PDFs don't define how an option looks when it is selected. Such an option can't be selected. Filling it raises an [`UnsupportedFeatureError`](basic.md#handle-errors), which is also a `ValueError`, and nothing is changed. The [generated JSON schema](inspect.md#generate-a-json-schema-that-describes-a-pdf-form) leaves it out, so the CLI rejects its index as invalid input.

## Fill dropdown field

A dropdown can be filled with either the [index](#option-indices) or the text of an option. For example, to fill [this PDF](pdfs/sample_template_with_dropdown.pdf):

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

A `string` value that matches several different options is rejected. For example, two options can have the same displayed text but different export values. Filling such a value raises an [`InvalidInputError`](basic.md#handle-errors), which is also a `ValueError`, and nothing is changed. Use the option index instead. The [generated JSON schema](inspect.md#generate-a-json-schema-that-describes-a-pdf-form) rejects these values too.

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
        By default, PyPDFForm preserves a signature image's aspect ratio. To stretch the image to the field bounds, set the `preserve_aspect_ratio` property to `False` on the signature field:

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

Filling an image field shows the image in the field and keeps the field, so filling it again replaces the image, also after you write the PDF and open it again. The image is stretched to the field's bounds, inside its border. A transparent PNG stays transparent, so the field's background shows through. The field keeps its actions, so in Adobe Acrobat a field that imports images still lets a reader choose another one.

After filling, the field's `value` is `None`, as in a PDF opened again: the field shows the image but doesn't hold it as a value, and a later fill without the field leaves the image as it is.

The examples below use [this PDF](pdfs/sample_template_with_image_field.pdf), [this image](https://github.com/chinapandaman/PyPDFForm/raw/master/image_samples/sample_image.jpg) and [this PNG](https://github.com/chinapandaman/PyPDFForm/raw/master/image_samples/sample_png_image.png):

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
    === "Replace Image"
        To replace the image, fill the field again:

        ```python
        from PyPDFForm import PdfWrapper

        PdfWrapper("sample_template_with_image_field.pdf").fill(
            {"image_1": "sample_image.jpg"},
        ).write("output.pdf")

        replaced = PdfWrapper("output.pdf").fill(
            {"image_1": "sample_png_image.png"},
        )

        replaced.write("replaced.pdf")
        ```
    === "Draw on Page"
        PyPDFForm 7 and earlier draw the image on the page and remove the field, as for a signature field. To do that, set the `draw_on_page` property to `True` on the image field before filling it:

        ```python
        from PyPDFForm import PdfWrapper

        pdf = PdfWrapper("sample_template_with_image_field.pdf")
        pdf.widgets["image_1"].draw_on_page = True
        pdf.fill(
            {"image_1": "sample_image.jpg"},
        )

        pdf.write("output.pdf")
        ```

        The setting applies to the next image you fill the field with. It isn't stored in the PDF, so a PDF you open again starts with `False`.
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
    === "draw_on_page.yaml"
        ```yaml
        image_1:
          path: sample_image.jpg
          draw_on_page: true
        ```
    === "Command"
        ```shell
        pypdfform fill sample_template_with_image_field.pdf -f data.yaml -o output.pdf
        ```

???+ note "When to draw the image on the page"
    A filled image field is a form field, so a viewer that hides form fields hides its image too. With `need_appearances=True`, a viewer can also draw the field itself without the image. In the tested renderers, Poppler and MuPDF did that. PDFium, Apple CoreGraphics and Adobe Acrobat showed the image. See the [viewer and renderer matrix](viewers.md#differences-between-renderers).

    Set `draw_on_page` when the image must stay visible in such viewers. A drawn image is part of the page, so it can't be replaced by filling the field. A transparent PNG drawn on the page lets the page show through.
