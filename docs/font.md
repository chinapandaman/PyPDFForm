# Register fonts

???+ info
    This section applies to PyPDFForm's Python API. In the CLI, you do not
    register fonts separately or reference them by a custom registered name.
    For CLI commands that accept a `font` value, provide the path to the
    `.ttf` file directly.

PyPDFForm enables the use of custom fonts in certain APIs. To use a custom font, you must first register its TrueType (.ttf) file.

For example, to use a font from the [Liberation Serif](https://fonts.adobe.com/fonts/liberation-serif) family, register its TrueType file (e.g., [LiberationSerif-BoldItalic.ttf](https://github.com/chinapandaman/PyPDFForm/blob/master/font_samples/LiberationSerif-BoldItalic.ttf)) as follows:

=== "File Path"
    ```python
    from PyPDFForm import PdfWrapper

    form = PdfWrapper("sample_template.pdf")
    form.register_font("new_font_name", "LiberationSerif-BoldItalic.ttf")
    ```
=== "Open File Object"
    ```python
    from PyPDFForm import PdfWrapper

    form = PdfWrapper("sample_template.pdf")
    with open("LiberationSerif-BoldItalic.ttf", "rb+") as font_file:
        form.register_font("new_font_name", font_file)
    ```
=== "Bytes File Stream"
    ```python
    from PyPDFForm import PdfWrapper

    form = PdfWrapper("sample_template.pdf")
    with open("LiberationSerif-BoldItalic.ttf", "rb+") as font_file:
        form.register_font("new_font_name", font_file.read())
    ```

In this example, `LiberationSerif-BoldItalic.ttf` is registered as `new_font_name`. You can now reference this font in other PyPDFForm APIs using the name `new_font_name`.

Registering the same name and font bytes again reuses the embedded font. This also applies to registrations carried over to extracted pages and merged PDFs. If you register different font bytes under the same name, the latest registration determines which font the name selects.

Repeated calls to `draw()` with a custom font on the same page reuse matching font resources. Drawing characters that require a different subset of the font can add another resource. Fields and their generated appearances share the registered font separately from these drawing subsets.

???+ info "Thread safety"
    If your application uses multiple threads, run PyPDFForm and ReportLab
    operations one at a time when working with custom fonts.

## Get registered fonts

To see which fonts have been registered, access the `fonts` attribute of the `PdfWrapper` object:

```python
from PyPDFForm import PdfWrapper

form = PdfWrapper("sample_template.pdf")
form.register_font("new_font_name", "LiberationSerif-BoldItalic.ttf")

print(form.fonts)
```

The `fonts` attribute lists the names of the registered fonts.
