# Other utilities

PyPDFForm offers additional utilities similar to other PDF libraries.

This section of the documentation uses [this PDF](pdfs/sample_template.pdf) as an example.

## Blank PDFs

=== "Library"
    Use the `BlankPage` class with `PdfWrapper` to create blank PDFs.

    === "Single Page"
        The following example generates a PDF with a single blank page:

        ```python
        from PyPDFForm import BlankPage, PdfWrapper

        blank_pdf = PdfWrapper(BlankPage())

        blank_pdf.write("output.pdf")
        ```
    === "Custom Page Size"
        By default, `BlankPage` creates a letter-size blank page (612 x 792 points, or 8.5 x 11 inches). To change the dimensions, specify `width` and `height` in points, as numbers of at least 0:

        ```python
        from PyPDFForm import BlankPage, PdfWrapper

        blank_pdf = PdfWrapper(BlankPage(width=595.35, height=841.995))  # A4 size

        blank_pdf.write("output.pdf")
        ```
    === "Multiple Pages"
        To create a blank PDF with multiple pages, multiply the `BlankPage` object by the number of pages you need:

        ```python
        from PyPDFForm import BlankPage, PdfWrapper

        blank_pdf = PdfWrapper(BlankPage() * 3)  # 3 pages of letter size

        blank_pdf.write("output.pdf")
        ```
=== "CLI"
    From the CLI, create blank PDFs with `create blank`:

    === "Single Page"
        ```shell
        pypdfform create blank -o output.pdf
        ```
    === "Custom Page Size"
        ```shell
        pypdfform create blank -o output.pdf \
            --width 595.35 \
            --height 841.995
        ```
    === "Multiple Pages"
        ```shell
        pypdfform create blank -o output.pdf -c 3
        ```

## Extract pages

???+ warning
    Each page is extracted on its own, without content from other pages. Links and other actions that go to another page, such as a navigation button's, are removed, even when that page is extracted too. A field shared with other pages keeps only its widgets on the extracted page.

    Extraction raises an [`UnsupportedFeatureError`](basic.md#handle-errors), which is also a `ValueError`, if a page refers to another page's content in any other way, such as a button that resets a field on another page.

    In a damaged PDF, the parent fields of a field can loop back on themselves, for example when two fields are each other's parent. Extracting a page that keeps only part of such a field can also raise an `UnsupportedFeatureError`.

    Extraction is not redaction. Content the extracted page uses itself, including resources it shares with other pages, is kept.

=== "Library"
    The `PdfWrapper` object has a `.pages` attribute, which is a `PdfArray` containing one `PdfWrapper` object per page:

    ```python
    from PyPDFForm import PdfWrapper

    first_page = PdfWrapper("sample_template.pdf").pages[0]
    first_page.fill(
        {
            "test": "test_1",
            "check": True,
        },
    )

    first_page.write("output.pdf")
    ```
=== "CLI"
    The CLI equivalent is `create extract`:

    ```shell
    pypdfform create extract sample_template.pdf \
        --start 1 \
        --end 1 \
        -o output.pdf
    ```

## Merge multiple PDFs

???+ note
    When merging PDF forms with duplicate field names, PyPDFForm automatically renames conflicting fields by appending a unique, randomly generated suffix. This means some field names in the merged PDF will differ from their original names. The fields are also renamed in the `PdfWrapper` objects being merged. Adding an empty `PdfWrapper` returns the other `PdfWrapper` itself, not a copy.

    To get predictable names instead, [merge with predictable field names](#merge-with-predictable-field-names). To avoid renaming, give duplicate fields unique names across all input PDFs before merging. See [Change field name](style.md#change-field-name).

=== "Library"
    You can merge multiple PDF files by adding their `PdfWrapper` objects together. For example, to merge [this PDF](https://www.w3.org/WAI/ER/tests/xhtml/testfiles/resources/pdf/dummy.pdf) and [this PDF](pdfs/sample_template.pdf):

    === "Default Page Order"
        ```python
        from PyPDFForm import PdfWrapper

        pdf_one = PdfWrapper("dummy.pdf")
        pdf_two = PdfWrapper("sample_template.pdf")
        merged = pdf_one + pdf_two

        merged.write("output.pdf")
        ```
    === "Custom Page Order"
        ```python
        from PyPDFForm import PdfWrapper

        pdf_one = PdfWrapper("dummy.pdf")
        pdf_two = PdfWrapper("sample_template.pdf")
        merged = pdf_two.pages[0] + pdf_one + pdf_two.pages[1:]

        merged.write("output.pdf")
        ```
    === "Bulk Merge"
        When merging a large number of PDF files, use the `PdfArray.merge` method for better performance. It always returns a new `PdfWrapper`, which is empty when the array is empty:

        ```python
        from PyPDFForm import PdfArray, PdfWrapper

        pdfs = PdfArray(
            [
                PdfWrapper("dummy.pdf"),
                PdfWrapper("sample_template.pdf"),
                # can get very large
            ]
        )
        merged = pdfs.merge()

        merged.write("output.pdf")
        ```
=== "CLI"
    For CLI merges, pass the input PDFs to `create merge`:

    === "Default Page Order"
        ```shell
        pypdfform create merge dummy.pdf sample_template.pdf -o output.pdf
        ```
    === "Custom Page Order"
        ```shell
        pypdfform create extract sample_template.pdf --start 1 --end 1 -o first_page.pdf
        pypdfform create extract sample_template.pdf --start 2 -o remaining_pages.pdf
        pypdfform create merge first_page.pdf dummy.pdf remaining_pages.pdf -o output.pdf
        ```

## Merge with predictable field names

PyPDFForm can also merge PDF forms without changing the inputs, giving duplicate field names predictable new names. The first field with a name keeps it, the second becomes `<name>-1`, the third `<name>-2`, and so on, skipping a name that an input already uses, also as a part between periods of a longer name, such as `a-1` in `a-1.x`. A top-level field with a duplicate name is renamed with the fields below it, so with [full names](basic.md#use-full-name-for-pdf-form-fields), `outer.name` becomes `outer-1.name`. Without full names, a field below is renamed too when its own name is a duplicate, so `outer.name` becomes `outer-1.name-1`. A renamed name is replaced in every field name of that input, also as a part between periods of a name such as `a.x`, so fields that one name fills together stay together. Fields without a name keep it. A duplicate name made only of periods, such as `.`, can't be renamed, so merging raises an [`UnsupportedFeatureError`](basic.md#handle-errors).

The new names are reported for the keys you use to fill and inspect widgets. Fields that PyPDFForm doesn't give access to, such as push buttons, are renamed the same way but aren't listed. As with `+` and `merge()`, merging two or more PDFs can drop fields that have no widget on a page, such as a top-level field without one.

=== "Library"
    Use the `merge_forms` method of `PdfArray`. It returns the merged `PdfWrapper` and, for each input, a dictionary from each key of its `widgets` to that widget's key in the merged PDF. For example, to merge two copies of [this PDF](pdfs/sample_template.pdf):

    ```python
    from PyPDFForm import PdfArray, PdfWrapper

    pdfs = PdfArray(
        [
            PdfWrapper("sample_template.pdf").fill({"test": "first"}),
            PdfWrapper("sample_template.pdf").fill({"test": "second"}),
        ]
    )
    merged, names = pdfs.merge_forms()

    print(names[1]["test"])  # test-1
    merged.write("output.pdf")
    ```

    To raise an [`InvalidOperationError`](basic.md#handle-errors) instead of renaming fields, use `merge_forms(collisions="error")`. The error lists every duplicate name of each input, comparing it with the earlier inputs as they are, before any renaming. The merged PDF uses the settings and registered fonts of the first input that isn't empty. All inputs must either use [full names](basic.md#use-full-name-for-pdf-form-fields) or not; otherwise, an [`InvalidInputError`](basic.md#handle-errors) is raised.
=== "CLI"
    Set `--collisions` to `rename` when running `create merge`. It prints a JSON list with, for each input, an object from each of its widget keys, as `inspect data` lists them, to that widget's key in the merged PDF:

    ```shell
    pypdfform create merge sample_template.pdf sample_template.pdf \
        -o output.pdf \
        --collisions rename
    ```

    To exit with an error instead of renaming fields, set `--collisions` to `error`. As with `inspect data`, fields without a name are left out of the printed names unless you use [full names](basic.md#use-full-name-for-pdf-form-fields).

## Change PDF version

PyPDFForm allows you to set the PDF version to any supported value up to 2.0: one of `"1.0"` to `"1.7"`, or `"2.0"`. Another value, such as `"9.9"` or the number `1.7`, raises an [`InvalidInputError`](basic.md#handle-errors):

=== "Library"
    ```python
    from PyPDFForm import PdfWrapper

    new_version = PdfWrapper("sample_template.pdf").change_version("2.0")
    new_version.write("output.pdf")
    ```
=== "CLI"
    From the CLI, set the version with `update version`:

    ```shell
    pypdfform update version sample_template.pdf -v 2.0 -o output.pdf
    ```

Otherwise, the output keeps the template's PDF version, unless an operation adds something that needs a newer version. For example, adding a form field to a PDF 1.1 document makes it PDF 1.2. A version you set is kept for what the PDF already contains, and later operations can raise it again.
