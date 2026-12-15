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

    Taking a page raises an [`UnsupportedFeatureError`](basic.md#handle-errors), which is also a `ValueError`, if the page refers to another page's content in any other way, such as a button that resets a field on another page. Only the pages you take raise it, so you can still take the other pages.

    In a damaged PDF, the parent fields of a field can loop back on themselves, for example when two fields are each other's parent. Extracting a page that keeps only part of such a field can also raise an `UnsupportedFeatureError`.

    Extracting a range of pages can rename fields. See [how fields are renamed](#how-fields-are-renamed).

    An extracted page keeps the fonts that its fields use and the fonts registered with [`register_font`](font.md). Other fonts of the form are left out.

    Extraction is not redaction. Content the extracted page uses itself, including resources it shares with other pages, is kept.

=== "Library"
    The `PdfWrapper` object has a `.pages` attribute, which is a `PdfArray` containing one `PdfWrapper` object per page. Each page is built the first time you take it, so taking one page from a large PDF is fast. The list keeps the PDF as it was when you got it. To include later changes, such as filled fields, get `.pages` again:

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
    If fields in different PDFs have the same name, PyPDFForm renames them in the merged PDF. The first field keeps its name, the second becomes `<name>-1`, the third becomes `<name>-2`, and so on. See [how fields are renamed](#how-fields-are-renamed) for the details.

    To avoid renaming, give the fields different names before merging. See [Change field name](style.md#change-field-name).

=== "Library"
    Put the `PdfWrapper` objects in a `PdfArray` and call its `merge` method. For example, to merge [this PDF](https://www.w3.org/WAI/ER/tests/xhtml/testfiles/resources/pdf/dummy.pdf) and [this PDF](pdfs/sample_template.pdf):

    === "Default Page Order"
        ```python
        from PyPDFForm import PdfArray, PdfWrapper

        pdf_one = PdfWrapper("dummy.pdf")
        pdf_two = PdfWrapper("sample_template.pdf")
        merged, _ = PdfArray([pdf_one, pdf_two]).merge()

        merged.write("output.pdf")
        ```
    === "Custom Page Order"
        ```python
        from PyPDFForm import PdfArray, PdfWrapper

        pdf_one = PdfWrapper("dummy.pdf")
        pdf_two = PdfWrapper("sample_template.pdf")
        merged, _ = PdfArray([pdf_two.pages[0], pdf_one, pdf_two.pages[1:]]).merge()

        merged.write("output.pdf")
        ```

    `merge` returns two things: the merged `PdfWrapper` and the new field names. The names are a list with one dictionary per input. Each dictionary maps a key of that input's `widgets` to its key in the merged PDF:

    ```python
    from PyPDFForm import PdfArray, PdfWrapper

    pdfs = PdfArray(
        [
            PdfWrapper("sample_template.pdf").fill({"test": "first"}),
            PdfWrapper("sample_template.pdf").fill({"test": "second"}),
        ]
    )
    merged, names = pdfs.merge()

    print(names[1]["test"])  # test-1
    merged.write("output.pdf")
    ```

    To stop instead of renaming, use `merge(fail_on_duplicate_names=True)`. It raises an [`InvalidOperationError`](basic.md#handle-errors) that lists every duplicate name. Each input is compared with the earlier inputs as they are, before any renaming.

    The inputs don't change, and [field name changes](style.md#change-field-name) that aren't committed are left out of the merged PDF. The merged PDF uses the settings of the first input that isn't empty. If an input is encrypted, the merged PDF is encrypted like the first encrypted input, with the same owner password and permissions. The merged PDF gets the newest [PDF version](#change-pdf-version) of its inputs, since it has content from all of them. Settings of later inputs, such as `need_appearances`, aren't used, so they don't raise the version. All inputs must either use [full names](basic.md#use-full-name-for-pdf-form-fields) or not; otherwise, an [`InvalidInputError`](basic.md#handle-errors) is raised.

    The merged PDF has the fonts of every form, so fields keep their fonts. If different fonts use the same name in the PDFs, such as `/F1`, the later ones get a new name, so reading a field's `font` can give another name than before. Names given with [`register_font`](font.md) are only kept for the first input that isn't empty.

    ???+ warning
        Adding `PdfWrapper` objects with `+` is no longer supported. Replace `pdf_one + pdf_two` with `PdfArray([pdf_one, pdf_two]).merge().pdf`.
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

    The command prints the new field names as a JSON list with one object per input. Each object maps a widget key of that input, as `inspect data` lists them, to its key in the merged PDF. For example, merging two copies of a form renames the fields of the second copy:

    ```shell
    pypdfform create merge sample_template.pdf sample_template.pdf -o output.pdf
    ```

    To exit with an error instead of renaming, use `--fail-on-duplicate-names`. No file is written if names clash:

    ```shell
    pypdfform create merge sample_template.pdf sample_template.pdf \
        -o output.pdf \
        --fail-on-duplicate-names
    ```

    As with `inspect data`, fields without a name are left out of the printed names unless you use [full names](basic.md#use-full-name-for-pdf-form-fields).

### How fields are renamed

* **Skipped names:** A new name is skipped if an input already uses it, even as a part between periods of a longer name, such as `a-1` in `a-1.x`.
* **Fields inside other fields:** A top-level field with a duplicate name is renamed with the fields below it. With [full names](basic.md#use-full-name-for-pdf-form-fields), `outer.name` becomes `outer-1.name`. Without full names, a field below is renamed too when its own name is a duplicate, so `outer.name` becomes `outer-1.name-1`.
* **Names with periods:** A field named `a.b` and a field `b` inside `a` have the same full name, so they count as duplicates.
* **Fields filled together:** A duplicate name is replaced in every field name of that input, also as a part between periods of a name such as `a.x`. So fields that one name fills together stay together.
* **Slices and extracted page ranges:** Pages joined by a slice, such as `pages[1:]`, or by `create extract` rename a field only if an earlier page has the same key or full name. With full names, `outer.name` becomes `outer.name-1`. Other fields keep their names. So do push buttons and other fields that PyPDFForm doesn't give access to, unless a renamed field on the same page has the same name.
* **Buttons and links that act on fields:** An action that resets, submits, or hides a renamed field by name uses its new name. JavaScript isn't changed.
* **Fields that can't be renamed:** Fields without a name keep it. Merging raises an [`UnsupportedFeatureError`](basic.md#handle-errors) for a duplicate name made only of periods, such as `.`.
* **Fields that aren't listed:** Fields that PyPDFForm doesn't give access to, such as push buttons, are renamed by `merge` the same way, but aren't in the returned or printed names.
* **Fields without widgets:** Merge keeps fields listed only in the form catalog. The same renaming and duplicate checks apply to them. They have no widget keys, so they don't appear in the returned or printed names.

### What a copy keeps

A one-input merge makes an independent copy. A slice of several pages combines separately extracted pages. Even when the slice contains every page, it leaves out document-level information that extraction omitted.

| PDF content | Whole document copy | Extract one page | Slice of several pages | Create fields | Merge several documents |
| --- | --- | --- | --- | --- | --- |
| Metadata | Kept | Title only | Title of first page | Kept | Title of first nonempty input |
| Fields | Kept | Page widgets and their field trees, pruned of excluded widgets | Extracted fields with [slice naming](#how-fields-are-renamed) | Existing fields plus new widgets | All field trees with [merge naming](#how-fields-are-renamed) |
| Form defaults | Kept | Copy the default appearance to fields that use it. Omit form alignment | As for extraction | Existing defaults kept | Copy the default appearance to fields that use it. Omit form alignment |
| Calculation order (`/CO`) | Kept | Omitted | Omitted | Existing order kept | References remapped to merged fields in input order |
| Annotations and links | Kept | Remap page references and omit links to excluded pages | As for extraction, even between selected pages | Keep existing annotations and attach new widgets to their pages | Remap references to destination pages. Reject extra references to the source page tree or indirect AcroForm |
| Actions | Kept | Omit document actions and jumps to excluded pages. Reject other references to excluded pages or fields | As for extraction, with renamed field targets | Existing actions kept | Omit document actions and update named form targets. Leave JavaScript unchanged |
| Fonts and shared resources | Kept | Keep page resources, used form fonts and registered fonts | Combine extracted resources | Keep existing resources and add those needed by new fields | Keep page resources and form fonts, renaming conflicting fonts |
| Encryption | Kept | Source settings | First encrypted input | Kept | First encrypted input |
| Version and extensions | Kept | Source version and extensions | As for merge | Keep extensions and raise version for new features as needed | Newest version and combined extensions, keeping the highest level for each pre-2.0 extension |

When combining documents, merge skips null and missing objects in the field list and calculation order. It also skips calculation references to fields that have left the form. A list of the wrong type or a live entry of the wrong type, such as a page in the calculation order, raises [`UnsupportedFeatureError`](basic.md#handle-errors).

Private entries on copied fields travel with those fields. Extraction and multi-input merge build new catalogs and omit unrelated catalog entries. References to an original catalog on a page or annotation point to the new catalog. If a page or another copied object links directly to the old page tree or indirect AcroForm, merge raises `UnsupportedFeatureError`. Copying either could bring back the source pages or a second field tree. The error gives the input number, counting from one, and the path to the reference.

Extraction and field removal cannot be used for redaction. A page can still use text, images or other resources shared with a removed page or field.

## Change PDF version

PyPDFForm allows you to set the PDF version to `"1.0"` through `"1.7"`, or `"2.0"`. In the library, the version must be a string. Any other value, such as `"9.9"` or the number `1.7`, raises an [`InvalidInputError`](basic.md#handle-errors).

For example, to set the version to 2.0:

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

Otherwise, the output keeps the template's PDF version, unless an operation adds something that needs a newer version. For example, adding a form field to a PDF 1.1 document makes it PDF 1.2. A version you set is kept for what the PDF already contains, and later operations can raise it again. A [merged PDF](#merge-multiple-pdfs) gets the newest version of its inputs, and an [extracted page](#extract-pages) keeps the version of its PDF.
