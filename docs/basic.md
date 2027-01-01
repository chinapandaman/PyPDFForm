# Basic Usage

This page introduces PyPDFForm's Python API, CLI, and global options. It also explains how to [process untrusted files](#process-untrusted-files) and lists the [verification status](#verification-status) of features such as encryption and digital signatures.

=== "Library"
    The main user interface of the library is the `PdfWrapper` class. It implements most PyPDFForm APIs and accepts various optional parameters, the most important of which is the PDF form template.

    For example, to use [this PDF](pdfs/sample_template.pdf) as a template, instantiate the `PdfWrapper` object as follows:

    === "File Path"
        ```python
        from PyPDFForm import PdfWrapper

        pdf = PdfWrapper("sample_template.pdf")
        ```
    === "Open File Object"
        ```python
        from PyPDFForm import PdfWrapper

        with open("sample_template.pdf", "rb+") as template:
            pdf = PdfWrapper(template)
        ```
    === "Bytes File Stream"
        ```python
        from PyPDFForm import PdfWrapper

        with open("sample_template.pdf", "rb+") as template:
            pdf = PdfWrapper(template.read())
        ```

    ???+ tip
        PyPDFForm provides an adapter for different file interaction methods in Python, which allows you to pass your PDF form to `PdfWrapper` as a file path, an open file object, or a `bytes` file stream. File paths can be strings or path objects such as `pathlib.Path`. This file adaptation applies to all PyPDFForm APIs. You can replace file path parameters with file objects or streams throughout the documentation.

        Open PDFs, fonts, images and digital IDs in binary mode, and JavaScript files in text mode. If a file object's `read()` returns anything other than `bytes` for a binary input, PyPDFForm raises an [`InvalidInputError`](#handle-errors) that is also a `TypeError`. A path that does not exist raises an `InvalidInputError` that is also a `FileNotFoundError`.

        To start without a template, use `PdfWrapper()`.
=== "CLI"
    To see CLI help, run:

    ```shell
    pypdfform -h
    ```

    The CLI shows help for available commands and usage. Subcommands show their own help when run without arguments or options.

    Structured input passed with `--file/-f` can be JSON or YAML. For example, the [fill](fill.md) command accepts the same field mapping in either format:

    === "data.json"
        ```json
        {
            "test": "test_1",
            "check": true,
            "test_2": "test_2",
            "check_2": false,
            "test_3": "test_3",
            "check_3": true
        }
        ```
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
        pypdfform fill sample_template.pdf -f data.json -o output.pdf
        ```

    In this data, a whole number with a decimal point, such as `1.0`, can be used where an integer is needed. It is read as `1`. The same is true for data given as options, such as `--dropdown_1 1.0` for `fill`. For other integer options, such as `--start` of `create extract`, write `1`.

## Manage caches in a worker

PyPDFForm caches PDF, font and image data in each Python process and reuses it across wrappers. The caches can keep input bytes, decrypted content and filled values after you drop a wrapper. The shared caches have a budget of 32 MiB of estimated data. Each live wrapper can also keep its last unencrypted output outside that budget.

Caching starts enabled, and the controls affect every thread in the process. Call `CacheControl.clear()` between jobs to release cached data. To stop caching, call `CacheControl.disable()` in each worker before it accepts jobs. `CacheControl.enable()` turns it back on, and `CacheControl.is_enabled()` reports the setting.

```python
from PyPDFForm import CacheControl, PdfWrapper

template = "sample_template.pdf"
pdf = PdfWrapper(template).fill({"test": "first"})
CacheControl.clear()
assert PdfWrapper(pdf.read()).data["test"] == "first"

CacheControl.disable()
assert not CacheControl.is_enabled()
pdf = PdfWrapper(template).fill({"test": "second"})
assert PdfWrapper(pdf.read()).data["test"] == "second"
CacheControl.enable()
```

Clearing caches doesn't securely erase data or guarantee that the process returns memory to the operating system.

## Process untrusted files

If your application accepts untrusted PDFs, images, or fonts, **isolate the work before opening any file**. Even constructing a `PdfWrapper` or running a CLI inspection command parses the PDF. Neither the library nor the CLI sets a time or memory limit for the job.

For a service that fills uploaded forms, take these steps for each request.

1. Limit the total upload size as files arrive. Cap the number of concurrent jobs. Choose the file paths yourself, including paths for [signature](fill.md#fill-signature-field) and [image](fill.md#fill-image-field) fields in the fill data. A path from a user could make PyPDFForm read an image or digital ID it shouldn't, such as another user's, and sign with that ID.
2. Start a fresh, low-privilege worker with access only to its inputs, a private working directory, and the software it needs. Keep application credentials and network access out of the worker.
3. Limit CPU time, memory, temporary storage, and output size before the worker opens the files. Set a deadline outside the worker. Even a small file can take a lot of memory to open.
4. Check the page count inside the worker, since counting pages requires parsing the PDF. Open the form with `pdf = PdfWrapper(path)` and reject it if `len(pdf.pages)` exceeds your limit. The CLI doesn't report a page count, so run this check in the Python environment where the CLI is installed before calling `pypdfform fill`. Other tools can undercount pages in a damaged PDF.
5. If the job exceeds its deadline or a resource limit, stop the worker and its child processes. Discard partial output on any failure and clean up the working directory after every job.

Choose limits by measuring the largest jobs you expect to accept. The limits in PyPDFForm's [isolated tests](dev_test.md#malformed-and-cyclic-pdfs) apply only to those test runs.

Treat the output as untrusted too. [JavaScript](acro_js.md) in an uploaded PDF can stay in the filled PDF. See OWASP's [guidance on processing uploaded documents](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Document_and_Media_Rendering_Cheat_Sheet.html) for more on isolation.

## Verification status

| Feature | Status and limitations |
| --- | --- |
| Encryption | **Tested** with RC4 and AES on PDFs that open without a password. PyPDFForm keeps the encryption, owner password, and permissions. It doesn't enforce those permissions, so it can fill a form even when the PDF forbids filling. A [merge](utils.md#merge-multiple-pdfs) uses the first encrypted input's settings. PDFs that need a password to open are **unsupported**. |
| Preserving existing digital signatures | **Tested.** PyPDFForm keeps a [signed PDF](#signed-pdfs) byte for byte and rejects every change to it. It doesn't check that a signature is valid. |
| Digital signatures | **Tested** with PKCS#12 digital IDs with RSA keys from 2048 to 4096 bits, which PyPDFForm's tests check with an independent CMS validator. [Filling a signature field](fill.md#sign-with-a-digital-id) signs the whole PDF by default and makes it [final](#signed-pdfs), so every signer signs in the same fill. Signing needs [appearance streams](fill.md#appearance-streams-for-signing) for every text field and dropdown with a value, so it can need `generate_appearance_streams=True`. The signing time is the computer's, with no timestamp service, and PyPDFForm checks no certificate trust or revocation. Poppler's `pdfsig` and OpenSSL [found the signatures valid](viewers.md#digital-signatures). Adobe Acrobat found them unchanged since signing. It called them valid when the digital ID was the reader's own, and their validity unknown for a signer it didn't trust. |
| Accessibility | **Unverified.** [Merging PDFs](utils.md#merge-multiple-pdfs) and [extracting pages](utils.md#extract-pages) drop document tags and language. Drawing a [signature](fill.md#draw-a-signature-image) or [image](fill.md#fill-image-field) with `draw_on_page` replaces its field with an untagged image. If the field had a tag, that tag still points to the removed field. Filling an image field without `draw_on_page` keeps the field and its tag. Check tags and field labels, then test [reading and tab order](https://www.w3.org/WAI/WCAG21/Techniques/pdf/PDF3) with a screen reader and keyboard. |
| PDF/A | **Unverified.** Merging PDFs and extracting pages drop PDF/A identification and output intents. PDF/A forbids setting `/NeedAppearances` to true (`need_appearances=True` or `--need-appearances`). A transparent image in a signature or image field can add a soft mask (`/SMask`), which PDF/A-1 forbids. PDF/A-2 and later require [appearance streams](#handling-appearance-streams) for fields with nonzero width or height. By default, filling text fields and dropdowns removes their streams. Validate the output against the required profile with [veraPDF](https://docs.verapdf.org/validation/). |

## Signed PDFs

A PDF is signed when one of its fields holds a digital signature, including a PDF you [signed with `fill()`](fill.md#sign-with-a-digital-id). Signature flags, an empty signature field or usage rights alone don't make a PDF signed.

To preserve existing signatures, PyPDFForm treats a signed PDF as read-only:

* `read()` and `write()` give the PDF's bytes as you opened them, whatever the [appearance options](#handling-appearance-streams).
* Any change raises an [`InvalidOperationError`](#handle-errors) before anything changes, even one with no effect, such as `fill({})`. That includes filling, even to sign another signature field, changing a field's properties or value, creating, renaming or removing fields, drawing, annotating, registering fonts, setting the title or JavaScript, changing the version, [extracting pages](utils.md#extract-pages) and [merging](utils.md#merge-multiple-pdfs).
* CLI commands that change a PDF fail the same way and write nothing.

PyPDFForm can't remove a signature, so keep an unsigned copy to edit. It doesn't check that a signature is valid either. Use a [signature validator](fill.md#check-the-signature) for that.

## Handling appearance streams

For a PDF viewer to display content in a form field (especially text fields), it needs an "appearance stream." This stream defines how the field's content is rendered.

By default, when PyPDFForm fills a text field or dropdown, or changes how one looks, such as its font or alignment, it removes the field's old appearance stream, and the PDF viewer draws the field with its new value. A field is filled when its value is in the data or differs from the one in the PDF. Other fields keep their appearance streams.

Check the [viewer and renderer matrix](viewers.md) for differences in fonts, line breaks, dropdowns and printing. PyPDFForm offers two other ways to handle appearance streams.

=== "Library"
    Appearance stream handling options are set with keyword arguments when instantiating `PdfWrapper`.

    === "Let the Viewer Generate Appearances"
        Set `need_appearances=True` to instruct the PDF viewer to generate appearance streams. A viewer may also redraw fields you left unchanged.

        ```python
        from PyPDFForm import PdfWrapper

        pdf = PdfWrapper("sample_template.pdf", need_appearances=True)
        ```

    === "Let PyPDFForm Generate Appearances"
        Set `generate_appearance_streams=True` to use PyPDFForm's [built-in generator](#built-in-generator). This is a good fallback if the PDF viewer lacks the ability to generate its own appearance streams.

        ```python
        from PyPDFForm import PdfWrapper

        pdf = PdfWrapper("sample_template.pdf", generate_appearance_streams=True)
        ```
=== "CLI"
    Appearance stream handling options are set with global options when running a command.

    === "Let the Viewer Generate Appearances"
        ```shell
        pypdfform --need-appearances
        ```
    === "Let PyPDFForm Generate Appearances"
        Set `--generate-appearance-streams` to use PyPDFForm's [built-in generator](#built-in-generator).

        ```shell
        pypdfform --generate-appearance-streams
        ```

[Signing with a digital ID](fill.md#appearance-streams-for-signing) fails when the PDF asks viewers to draw its fields, as `need_appearances=True` alone makes it do, or when a text field or dropdown with a value has no appearance stream. Filling one removes its stream by default, so to fill those fields and sign in one call, use the built-in generator. It draws the streams and removes the request to draw fields, also with `need_appearances=True`.

### Built-in generator

The built-in generator draws the text fields and dropdowns you change. For unchanged fields, it adds a missing appearance stream when the field has a value. It replaces an existing one only when it can tell that the displayed text is out of date.

For text beyond Western European characters, [set a TrueType font](style.md#change-text-field-font) that covers every character on the text field. This works for Latin, Greek, Cyrillic, Thai, Chinese, Japanese and Korean text. If the text doesn't fit a single-line field, PyPDFForm reduces the font size. It doesn't fully shape text, so marks such as Thai vowels and tone marks can overlap in some fonts. A viewer may draw the field differently while someone edits it.

???+ warning
    The built-in generator leaves these to the PDF viewer:

    * Comb text fields.
    * Password fields. Filling or changing one removes its appearance stream, even with the same value. One you leave alone keeps its appearance, even if that shows the password in plain text. The PDF stores the password unmasked, and [some viewers](viewers.md#differences-between-renderers), such as MuPDF, show it.
    * Centered or right-aligned dropdowns, and centered or right-aligned single-line text fields with only Western European text.
    * Text in other scripts, such as Arabic, Hebrew or Hindi, and Korean written as separate jamo.
    * Text with characters the field's font can't encode or doesn't have.
    * Dropdown labels that the font's encoding can't represent, even if the font has the glyphs.
    * Fields whose form doesn't give a font name or size. Some viewers leave these blank.

    A field whose width or height changes loses the border and background of its old appearance stream. If that stream held the only copy of the field's font, the viewer draws the field.

## Use full name for PDF form fields

According to section 12.7.3.2 of the [PDF standard](https://opensource.adobe.com/dc-acrobat-sdk-docs/pdfstandards/PDF32000_2008.pdf#page=442), PDF form fields can have fully qualified names constructed using the pattern `<parent_field_name>.<field_name>`.

PyPDFForm allows you to access fields by their full names. Without them:

* Fields of different types can share a name, such as a checkbox `group` and a radio button group `outer.group`. Only the one that comes last in the PDF can then be accessed, filled, and changed by that name.
* Fields of the same type that share a name are filled and changed together.
* Radio button groups that share a name are one group, so selecting an option clears the options of the others.

For example, to use [this PDF](pdfs/sample_template_with_full_key.pdf):

=== "Library"
    Set `use_full_widget_name` to `True` when instantiating `PdfWrapper`:

    ```python
    from PyPDFForm import PdfWrapper

    pdf = PdfWrapper("sample_template_with_full_key.pdf", use_full_widget_name=True)
    ```

    ???+ warning
        When using full names, the `update_widget_key` and `commit_widget_key_updates` methods of `PdfWrapper` are disabled and raise an [`InvalidOperationError`](#handle-errors), which is also a `NotImplementedError`, because full names involve both the field and its parent.
=== "CLI"
    Set the global option `--use-full-widget-name` when running a command:

    ```shell
    pypdfform --use-full-widget-name
    ```

    ???+ warning
        As with the library API, `pypdfform update rename` raises an error when called with `--use-full-widget-name`.

This enables accessing fields by their full names. For instance, you can access the checkbox labeled `Gain de 2 classes` using its full name `Gain de 2 classes.0` instead of its partial name `0`.

## Write to a file

=== "Library"
    The `PdfWrapper` acts as a file-like object, enabling you to write the processed PDF to another file-like object:

    === "Write to Disk File"
        ```python
        from PyPDFForm import PdfWrapper

        pdf = PdfWrapper("sample_template.pdf")

        with open("output.pdf", "wb+") as output:
            output.write(pdf.read())
        ```
    === "Write to Memory Buffer"
        ```python
        from io import BytesIO
        from PyPDFForm import PdfWrapper

        pdf = PdfWrapper("sample_template.pdf")

        with BytesIO() as output:
            output.write(pdf.read())
        ```

    Additionally, `PdfWrapper` offers a convenient `write` method to save the PDF directly.

    === "Write to Disk File"
        ```python
        from PyPDFForm import PdfWrapper

        pdf = PdfWrapper("sample_template.pdf")
        pdf.write("output.pdf")
        ```
    === "Write to Memory Buffer"
        ```python
        from io import BytesIO
        from PyPDFForm import PdfWrapper

        buff = BytesIO()

        pdf = PdfWrapper("sample_template.pdf")
        pdf.write(buff)

        buff.seek(0)
        ```

    When you pass a path, `write()` replaces the file only after the whole PDF has been written, so a failed write leaves the existing file unchanged. If writing to a stream fails, the stream may already contain part of the PDF, so discard it before you retry.
=== "CLI"
    The CLI is stateless. When a command writes a file, it either updates the input file in place or writes to the location specified by the `--output/-o` option.

## Handle errors

=== "Library"
    PyPDFForm raises these errors, which you can import from `PyPDFForm`:

    | Error | Raised when | Example |
    | --- | --- | --- |
    | `InvalidInputError` | A value or argument you passed is wrong. | A dropdown index that is out of range |
    | `UnsupportedFeatureError` | The PDF has content PyPDFForm can't process, because it is damaged or uses a feature PyPDFForm doesn't support. Changing the arguments doesn't help. | Parent fields that loop back on themselves |
    | `InvalidOperationError` | The arguments and the PDF are valid, but the operation isn't allowed. | Renaming fields when using full names |
    | `OutputError` | Writing the PDF failed. | Writing to a directory you don't have permission to write to |

    They are all subclasses of `PyPDFFormError`. Each one is also a built-in exception, such as `ValueError` or `TypeError`, so code that catches those keeps working. An error about a field starts with the field's type and name:

    ```python
    from PyPDFForm import InvalidInputError, PdfWrapper

    pdf = PdfWrapper("sample_template.pdf")

    try:
        pdf.widgets["check"].max_length = 5
    except InvalidInputError as error:
        print(error)  # Checkbox field 'check' does not support property 'max_length'.
    ```

    The name is written as Python writes a string: a backslash as `\\`, a line break or another character that doesn't print as an escape, such as `\n`, and a name with a single quote in double quotes, as in `"it's"`. A field without a name, which is keyed `None` without full names, reads as `None`, without quotes. So different fields' names read differently, also in a list of names.

    A file that can't be read, such as an image path that doesn't exist or data that isn't an image, raises an `InvalidInputError`. A file that can't be written raises an `OutputError`. You can also catch these as the original error, such as `FileNotFoundError`, `PermissionError`, or PIL's `UnidentifiedImageError`, which is kept as the cause:

    ```python
    from PyPDFForm import InvalidInputError, PdfWrapper

    pdf = PdfWrapper("sample_template_with_image_field.pdf")

    try:
        pdf.fill({"image_1": "missing.png"})
    except InvalidInputError as error:
        # Image field 'image_1': [Errno 2] No such file or directory: 'missing.png'
        print(error)
        print(isinstance(error, FileNotFoundError))  # True
    ```

    If the PDF reader reports a damaged file or a file that requires a password, PyPDFForm raises an `UnsupportedFeatureError`. For example, opening a truncated PDF can raise an error you can catch as either `UnsupportedFeatureError` or pypdf's `PdfStreamError`. A PDF processing error during appearance generation also raises an `UnsupportedFeatureError`. An error from the PDF writer while saving raises an `OutputError`.

    These errors keep the original exception type and the original exception as `__cause__`. Unexpected errors from the underlying libraries still propagate unchanged.
=== "CLI"
    When the input or the requested operation is the problem, a command exits with status 2 and names the option or file to change:

    ```shell
    pypdfform update field sample_template.pdf --field check --max_length 5
    ```

    ```
    Invalid value for --field: Checkbox field 'check' does not support property 'max_length'.
    ```

    When the PDF has content PyPDFForm can't process, or the output can't be written, a command exits with status 1 and prints one line starting with `Error:`. Other errors exit with status 1 and show a traceback. A command that fails doesn't write a PDF.

    If you cancel the [password prompt for a digital ID](fill.md#sign-with-the-cli), the command exits with status 130 for Ctrl+C and 1 for the end of input, and writes nothing.
