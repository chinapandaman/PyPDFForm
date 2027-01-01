# Fill PDF forms

PyPDFForm fills PDF forms from a mapping of field names to values. The library accepts this mapping as a Python dictionary. The CLI `fill` command accepts a YAML or JSON file or a set of field options.

Most fields use flat, non-nested values. Image and signature fields can also use nested CLI objects when you need per-field options such as `preserve_aspect_ratio` or `draw_on_page`.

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
| Signature field | A [`DigitalSignature`](#sign-with-a-digital-id), or a digital ID without a password as a file path, an open binary file object, or bytes | `5`, a file opened in text mode, an image |
| Signature field with [`draw_on_page`](#draw-a-signature-image), or image field | A file path, an open binary file object, or bytes | `5`, a file opened in text mode, a `DigitalSignature` |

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

By default, filling a signature field signs the PDF with a digital ID. To draw a handwritten signature image on the page instead, set the field's `draw_on_page` property to `True`.

???+ warning "Changed since PyPDFForm 7"
    PyPDFForm 7 and earlier drew a signature image whenever you filled a signature field. Filling one with an image now tries to read the image as a digital ID and raises an [`InvalidInputError`](basic.md#handle-errors) that says to enable `draw_on_page`. PyPDFForm never guesses from the file which one you meant. To keep drawing images, [set `draw_on_page`](#draw-a-signature-image).

### Sign with a digital ID

A digital ID is a PKCS#12 file, such as a `.p12` or `.pfx` file, that holds your private key and the certificate that names you. PyPDFForm signs with RSA keys from 2048 to 4096 bits and SHA-256, on your computer and with the time of its clock. It doesn't use a timestamp service. Choose ID paths yourself rather than taking them from users, as for [untrusted files](basic.md#process-untrusted-files).

The signature covers the whole PDF. The field keeps its widget, which shows `Digitally signed by` and the name in the ID's certificate, and the date and time in your computer's time zone. The certificate's name is all it shows, so it can't tell readers whether to trust the signer.

The examples below use [this PDF](pdfs/sample_template_with_signature.pdf) and a digital ID of your own, `signer.p12`:

=== "Library"
    === "Digital ID"
        Give the ID and its password as a `DigitalSignature`. It takes the ID as a file path, an open binary file object or bytes. A text password is encoded as UTF-8, and bytes are used as they are:

        ```python
        from getpass import getpass

        from PyPDFForm import DigitalSignature, PdfWrapper

        identity = DigitalSignature("signer.p12", password=getpass("Digital ID password: "))
        signed = PdfWrapper("sample_template_with_signature.pdf").fill(
            {"signature": identity},
            readonly=False,  # optional, set to True to make the filled PDF form read-only
        )

        signed.write("output.pdf")
        ```
    === "Without a Password"
        An ID without a password can be given as a file path, an open binary file object or bytes on its own:

        ```python
        from PyPDFForm import PdfWrapper

        signed = PdfWrapper("sample_template_with_signature.pdf").fill(
            {"signature": "signer.p12"},
        )

        signed.write("output.pdf")
        ```
    === "Fill and Sign"
        Fill the other fields in the same call. They are filled first, and the signature covers them. This example uses [this PDF](pdfs/sample_template_with_full_key.pdf) and generates appearance streams, as [explained below](#appearance-streams-for-signing):

        ```python
        from getpass import getpass

        from PyPDFForm import DigitalSignature, PdfWrapper

        identity = DigitalSignature("signer.p12", password=getpass("Digital ID password: "))
        signed = PdfWrapper(
            "sample_template_with_full_key.pdf", generate_appearance_streams=True
        ).fill(
            {
                "Nom Prénom P5": "Jane Roe",
                "Fait à": "Paris",
                "Signature17": identity,
            },
        )

        signed.write("output.pdf")
        ```
    === "Several Signers"
        Give each signature field its own ID. This example signs both fields on page 5 of [this PDF](pdfs/sample_template_with_full_key.pdf) with `john.p12` and `jane.p12`:

        ```python
        from getpass import getpass

        from PyPDFForm import DigitalSignature, PdfWrapper

        john = DigitalSignature("john.p12", password=getpass("John's password: "))
        jane = DigitalSignature("jane.p12", password=getpass("Jane's password: "))
        signed = PdfWrapper("sample_template_with_full_key.pdf").fill(
            {
                "Signature17": john,
                "Signature19": jane,
            },
        )

        signed.write("output.pdf")
        ```
=== "CLI"
    === "data.yaml"
        ```yaml
        signature: signer.p12
        ```
    === "Command"
        ```shell
        pypdfform fill sample_template_with_signature.pdf -f data.yaml -o output.pdf
        ```
    === "Fill and Sign"
        ```yaml
        Nom Prénom P5: Jane Roe
        Fait à: Paris
        Signature17: signer.p12
        ```

        ```shell
        pypdfform --generate-appearance-streams fill sample_template_with_full_key.pdf -f data.yaml -o output.pdf
        ```
    === "Several Signers"
        ```yaml
        Signature19: jane.p12
        Signature17: john.p12
        ```

        ```shell
        pypdfform fill sample_template_with_full_key.pdf -f data.yaml -o output.pdf
        ```

        The CLI asks for the password of `jane.p12`, then of `john.p12`, and signs `Signature19` first.
    === "Passwords From Standard Input"
        `passwords.json`, which a script writes, for example from a secret store:

        ```json
        {"signature": "the password of signer.p12"}
        ```

        ```shell
        pypdfform fill sample_template_with_signature.pdf -f data.yaml -o output.pdf --signature-passwords-from-stdin < passwords.json
        ```

#### What signing needs

* **One call for every signer.** Filling several signature fields with digital IDs signs them in the order you give them, each with its own ID. Each signature covers the PDF as it was when it was signed, including the signatures before it, and the last covers the whole file. If any field can't be signed, none is. You can't add a signature to a signed PDF later, even from PyPDFForm, so give every ID in the same call.
* **Each field once.** A mapping that gives a signature field more than once, such as a `MultiDict`, raises an `InvalidOperationError` before any ID is read, also for a field you draw.
* **An unsigned PDF.** After signing, the PDF is final. `read()` and `write()` give the signed bytes, and every change raises an `InvalidOperationError`, as for [any signed PDF](basic.md#signed-pdfs). Keep the unsigned PDF if you need to edit it again.
* **A field that can be signed.** It must be empty, writable and visible, with one widget on a page. The PDF must not be encrypted or have an XFA form, certification or usage rights. Otherwise filling raises an error and changes nothing.
* **Appearance streams** for every text field and dropdown with a value, as the [next section](#appearance-streams-for-signing) explains.

#### Appearance streams for signing

A signature covers the PDF's appearance streams, which show the fields. A PDF viewer draws a field itself when the form asks it to, or when the field has a value but no appearance stream, and the signature doesn't cover what it draws. So PyPDFForm signs only when:

* the form doesn't ask viewers to draw its fields (`/NeedAppearances`), as `need_appearances=True` or `--need-appearances` makes it do without the built-in generator, and
* each text field and dropdown with a value has an appearance stream. Empty fields may lack one.

Otherwise filling raises an `InvalidOperationError` that names the fields, and nothing is changed.

By default, filling a text field or dropdown removes its appearance stream. To fill and sign in one call, [generate appearance streams](basic.md#handling-appearance-streams):

* In Python, with `PdfWrapper(template, generate_appearance_streams=True)`.
* In the CLI, with `pypdfform --generate-appearance-streams fill input.pdf -f data.yaml -o output.pdf`.

Generate them too to sign, on its own, a PDF that asks viewers to draw its fields or has values without appearance streams, such as one filled earlier by default. Opening that PDF again by default can't sign it, since only the generator draws the missing streams. The generator [can't draw every field](basic.md#built-in-generator), so signing can still fail with it.

#### Sign with the CLI

* **Passwords.** The CLI asks for the password of each digital ID on the terminal, in the order of the fill data, naming the field, without showing what you type. Press Enter for an ID without a password. If the terminal can't hide what you type, the CLI fails before you type anything. Press Ctrl+C to stop, which exits with status 130. The end of input exits with status 1. Nothing is written in either case.
* **Passwords for scripts.** Add `--signature-passwords-from-stdin` and give a JSON object on standard input with each signature field to sign and the password of its ID, or `null` for an ID without one. It must have exactly those fields. Without a terminal or this option, the CLI fails without asking or reading any ID. A fill that signs no field, such as one that only draws images, never asks for a password.
* **No passwords in files or arguments.** The CLI never takes passwords in fill files or arguments, and an error about a signature field's entry doesn't show what the entry holds.
* **Reading IDs.** Before it asks for a password or reads standard input, the CLI checks the fill, reads each ID, and checks that the output path isn't one of them. That is the only time it reads an ID, so an ID can come from a named pipe, such as `<(...)` in Bash. ID paths are used as written, relative to the current directory, as image paths are, so `~` isn't your home directory.
* **Nested entries.** A field with a nested entry, such as `signature: {path: signer.p12}`, is signed too, unless the entry has `draw_on_page: true`.
* **Repeated keys.** The fill data can give each signature field only once, and each key of its nested entry once. YAML and JSON keep only the last of a repeated key, so the CLI fails instead, before it asks for a password. Other repeated fields keep their last value.
* **YAML merges.** For the signing order and for repeats, the keys of a merge (`<<`) count where the merge is written, in the order of its mappings, and a mapping merged again counts once. A mapping that merges a signature field, and a signature field's entry, can give `<<` only once, since PyYAML 6.0.4 and later keep only the last.

#### When signing fails

* **An ID that isn't PKCS#12,** such as an image, raises an `InvalidInputError` that says to enable `draw_on_page`.
* **A missing or wrong password** raises an `InvalidInputError` that says to check the ID and password.
* **A fill that fails or is interrupted,** such as by Ctrl+C, leaves the PDF and the fields as they were, and moves a file object you gave back to where it was. One that can't be moved back, such as a pipe, can't be read again, so give the ID again.

Some digital IDs, including some that Adobe Acrobat creates, hold a certificate with a serial number that isn't positive, which the certificate standard, RFC 5280, doesn't allow. When PyPDFForm loads such an ID, cryptography warns that a later version may reject it. The warning alone doesn't stop signing. In Python, the warning is a `CryptographyDeprecationWarning`. The CLI prints it as one line starting with `Warning:`. Warning filters, such as `PYTHONWARNINGS=ignore`, hide it in both. A new ID may not have the problem.

#### Check the signature

PyPDFForm doesn't check signatures. To check one, open the signed PDF in a signature validator, such as Adobe Acrobat, `pdfsig` from [Poppler](https://poppler.freedesktop.org/) or [pyHanko](https://docs.pyhanko.eu/). It shows whether the PDF changed since it was signed. Whether to trust the signer's certificate is a separate question, which the validator answers from its own trusted certificates. A self-signed ID is valid but not trusted.

Neither a read-only field nor a drawn signature image signs a PDF.

### Draw a signature image

To draw a handwritten signature image on top of the page content, set the `draw_on_page` property to `True` on the signature field before filling it. Filling then draws the image and removes the field, as PyPDFForm 7 and earlier did. A drawing doesn't sign the PDF.

The examples below use [this PDF](pdfs/sample_template_with_signature.pdf) and [this signature image](https://github.com/chinapandaman/PyPDFForm/raw/master/image_samples/sample_signature.png):

=== "Library"
    === "File Path"
        ```python
        from PyPDFForm import PdfWrapper

        pdf = PdfWrapper("sample_template_with_signature.pdf")
        pdf.widgets["signature"].draw_on_page = True
        pdf.fill(
            {"signature": "sample_signature.png"},
            readonly=False,  # optional, set to True to make the filled PDF form read-only
        )

        pdf.write("output.pdf")
        ```
    === "Open File Object"
        ```python
        from PyPDFForm import PdfWrapper

        pdf = PdfWrapper("sample_template_with_signature.pdf")
        pdf.widgets["signature"].draw_on_page = True
        with open("sample_signature.png", "rb+") as sig:
            pdf.fill(
                {"signature": sig},
                readonly=False,  # optional, set to True to make the filled PDF form read-only
            )

        pdf.write("output.pdf")
        ```
    === "Bytes File Stream"
        ```python
        from PyPDFForm import PdfWrapper

        pdf = PdfWrapper("sample_template_with_signature.pdf")
        pdf.widgets["signature"].draw_on_page = True
        with open("sample_signature.png", "rb+") as sig:
            pdf.fill(
                {"signature": sig.read()},
                readonly=False,  # optional, set to True to make the filled PDF form read-only
            )

        pdf.write("output.pdf")
        ```
    === "Aspect Ratio"
        By default, PyPDFForm preserves a signature image's aspect ratio. To stretch the image to the field bounds, set the `preserve_aspect_ratio` property to `False` on the signature field. It only affects drawings:

        ```python
        from PyPDFForm import PdfWrapper

        pdf = PdfWrapper("sample_template_with_signature.pdf")
        pdf.widgets["signature"].draw_on_page = True
        pdf.widgets["signature"].preserve_aspect_ratio = False
        pdf.fill(
            {"signature": "sample_signature.png"},
        )

        pdf.write("output.pdf")
        ```
=== "CLI"
    === "data.yaml"
        ```yaml
        signature:
          path: sample_signature.png
          draw_on_page: true
        ```
    === "aspect_ratio.yaml"
        ```yaml
        signature:
          path: sample_signature.png
          draw_on_page: true
          preserve_aspect_ratio: false
        ```
    === "Command"
        ```shell
        pypdfform fill sample_template_with_signature.pdf -f data.yaml -o output.pdf
        ```

Drawing works with every [appearance setting](basic.md#handling-appearance-streams). `draw_on_page` and `preserve_aspect_ratio` aren't stored in the PDF, so a PDF you open again starts with `draw_on_page` set to `False`. In the CLI, a signature field takes `preserve_aspect_ratio` only with `draw_on_page: true` in the same entry.

You can't change `draw_on_page` while a field has an image you assigned to its `value` but haven't filled. Set `value` to `None` first. A field that signs with a digital ID has no `value` to assign, since `fill()` takes the ID.

## Fill image field

An image field accepts the same input types as a signature field that draws an image: a file path, an open file object, or a bytes stream.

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
        PyPDFForm 7 and earlier drew the image on the page and removed the field, as a signature field with `draw_on_page` does. To do that, set the `draw_on_page` property to `True` on the image field before filling it:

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
    A filled image field is a form field, so a viewer that hides form fields hides its image too. With `need_appearances=True`, a viewer can also draw the field itself without the image. In the tested renderers, Poppler and MuPDF did that. PDFium, Apple CoreGraphics and Adobe Acrobat showed the image. See the [viewer and renderer matrix](viewers.md#image-fields).

    Set `draw_on_page` when the image must stay visible in such viewers. A drawn image is part of the page, so it can't be replaced by filling the field. A transparent PNG drawn on the page lets the page show through.
