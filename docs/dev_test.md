# Testing

PyPDFForm uses [pytest](https://pytest.org/) for testing and [coverage.py](https://coverage.readthedocs.io/)
for measuring test coverage. To run the tests, execute:

=== "Virtual Environment"
    ```shell
    coverage erase && coverage run -m pytest -n auto && coverage combine && coverage report --fail-under=100
    ```
=== "Development Container"
    ```shell
    test
    ```

The tests run in parallel with [pytest-xdist](https://pytest-xdist.readthedocs.io/), one worker per CPU, and `coverage combine` merges the workers' data. `coverage erase` first removes data from an earlier run. Leave out `-n auto` to run a single test or use a debugger such as `pudb` or `--pdb`.

Mark a test that takes several seconds with `@pytest.mark.slow`, such as `test_bulk_create_fields_stress_max`, so parallel runs start it first.

## Adding tests

Add only the tests needed to cover the changed behavior and maintain 100% coverage. Follow the [placement rule](#where-tests-go): extend the module it names, or create that module if it doesn't exist yet. Consult the maintainer before creating a new directory.

Leave expected PDF sample regeneration and visual regression comparison to the maintainer unless they explicitly delegate these tasks.

### Where tests go

Put a test in the first place that fits:

1. A test of a User Guide snippet goes in `tests/doc_examples/lib/` or `tests/doc_examples/cli/`, in the module named after the page.
2. A test that reproduces an issue, or uses a PDF made by a third-party tool or found online, goes in `tests/scenario/`.
3. Any other test that compares with an expected PDF goes in `tests/snapshots/`, and makes no other assertions.
4. A library test of PDF field structure that isn't tied to one operation, such as inherited, malformed and cyclic field trees, goes in `tests/behavior/field_tree/`.
5. Other library tests go in `tests/behavior/`. Tests of CLI-only behavior, such as errors and the entry point, go in `tests/cli/`.

Modules are named after User Guide pages, such as `test_fill.py` and `test_style.py`. A module longer than about 800 lines is split by operation, the way `behavior/` splits the Utils page into `test_pages.py`, `test_merge.py`, `test_slices.py` and others.

A doc example or scenario test can compare with an expected PDF and also make other assertions, since it mirrors one snippet or one issue. A library test that needs both is two tests with the same name, one in `snapshots/` that only compares and one in `behavior/` that only asserts:

```python
# tests/snapshots/test_prepare.py
def test_create_text_multiline(template_stream, expect_pdf):
    obj = PdfWrapper(template_stream).bulk_create_fields(
        [Fields.TextField(name="foo", page_number=1, x=100, y=100, multiline=True)]
    )

    expect_pdf(obj.read())


# tests/behavior/test_prepare.py
def test_create_text_multiline(template_stream):
    obj = PdfWrapper(template_stream).bulk_create_fields(
        [Fields.TextField(name="foo", page_number=1, x=100, y=100, multiline=True)]
    )

    assert obj.schema["properties"]["foo"]["type"] == ["string", "number", "null"]
```

Test modules contain only tests and their parametrize tables, and don't import each other. Helpers and fixtures are in `tests/support/`:

* `builders.py` builds PDFs for tests, such as nested, inherited, and cyclic field trees, fields with null entries, and forms with actions.
* `checks.py` reads and checks PDFs. It implements the [shared assertions](#shared-assertions).
* `cli.py` runs `pypdfform fill` for the CLI signing tests and checks the PDFs it signs.
* `corpus.py` reads the [corpus](#corpus) samples with pikepdf, without PyPDFForm.
* `isolated.py` runs one [malformed or cyclic case](#malformed-and-cyclic-pdfs) with resource limits on Linux.
* `samples.py` has the fixtures for [sample directories](#sample-pdfs), template streams, and fill data. `tests/conftest.py` loads it for every test.
* `sequences.py` runs the [operation sequences](#operation-sequences) and checks each step.
* `snapshots.py` implements [`expect_pdf`](#comparing-with-expected-pdfs).

### Shared assertions

An expected PDF only shows that the output hasn't changed, not that it is correct. `tests/conftest.py` has fixtures that check what a PDF contains instead. They are implemented in `tests/support/checks.py`, don't depend on an expected PDF, and behave the same on every platform:

| Fixture | Checks |
| --- | --- |
| `assert_page_ownership(stream)` | Every page is in the page tree, every annotation belongs to the page that lists it, and every widget of a listed field is on a page. |
| `assert_catalog_fields(stream, names)` | The AcroForm lists exactly the fields with these fully qualified names, and their widgets are exactly the widgets on the pages, each listed once. Fields without a widget, such as hidden fields, are listed by name only. |
| `assert_round_trip(pdf, data)` | The wrapper and its reopened output both read these values. |
| `assert_widgets_match_output(pdf)` | The wrapper has the same fields as its reopened output, with the same values and the same properties read from the PDF, such as geometry, flags, and tooltips. An unchecked checkbox matches whether it reads `False` or `None`. |
| `assert_valid_appearances(stream)` | Every `/AP` is a dictionary of appearance streams, and a widget with appearance states selects one of them or `/Off`. |
| `assert_annotations_preserved(before, after, changed)` | Every annotation has the same content on the same page in the same order, except the widgets of the `changed` fields. |

Use them when a change affects one of these properties. Not every PDF passes all of them. For example, `sample_template_sejda.pdf` lists fields whose widgets are on no page, so it fails `assert_page_ownership`.

### Sample PDFs

`pdf_samples` has two directories:

* `input/` has the PDFs that tests read, such as templates. The `pdf_samples` fixture is this directory, for example `os.path.join(pdf_samples, "sample_template.pdf")`.
* `expected/` has the expected PDFs, each named after the test that owns it: `expected/<directory under tests>/<module>/<test>.pdf`. For example, `tests/snapshots/test_fill.py::test_fill_sejda` owns `expected/snapshots/test_fill/test_fill_sejda.pdf`. A parametrized test adds its parameter ID, as in `<test>-<ID>.pdf`, with other characters than lowercase letters, digits, `_`, `.` and `-` escaped, so different IDs get different files, also on filesystems that ignore case. The `expected_pdfs` fixture is this directory.

A test that reads another test's expected PDF, for example to inspect a filled form, joins its path to `expected_pdfs`. Add new inputs to `input/`. Expected PDFs are added by [regenerating](#expected-pdf-environment) them.

### Corpus

The corpus is a set of samples from different producers. Together they cover hidden fields, fields that inherit their type or appearance, named hierarchies, shared names, fields on several pages, non-widget annotations, fonts, encryption, and Korean and Chinese field names.

`pdf_samples/corpus.json` lists them. For each sample, it records:

* `path`: its path in `pdf_samples/input/`.
* `source`: where it came from. `sources` says why each source's samples may be redistributed.
* `owner_password`: the owner password of an encrypted sample, when it is known. `make corpus` writes it for synthetic samples, and it is written by hand for others.
* `features`: what it covers.
* `read`: what `tests/support/corpus.py` reads from it with pikepdf, without PyPDFForm, such as its fields, annotations and encryption.

Five samples are synthetic: they cover what the other samples don't. They are in `pdf_samples/input/corpus/`, and `scripts/corpus.py` builds them with pikepdf.

To add a sample:

1. Make sure its source lets it be redistributed. If none of `sources` fits, add one that says why.
2. Add its `path` and `source` to `samples` in `pdf_samples/corpus.json`, or add a synthetic sample to `scripts/corpus.py`. Add `owner_password` too if the sample is encrypted and you know it.
3. Run `make corpus`. It builds the synthetic samples and rewrites `features` and `read` for every sample.
4. Check the new entry against the PDF before committing it. A value that PyPDFForm reads differently is a finding, not a reason to change the entry.

`tests/scenario/test_corpus.py` checks that:

* `corpus.json` lists every synthetic sample.
* Each entry is what `tests/support/corpus.py` reads now.
* Each `owner_password` opens its sample as its owner.
* PyPDFForm reads every recorded field, with and without full names.
* Extracting a page raises exactly for the recorded pages.

### Checking viewers

To repeat the checks in the [viewer and renderer matrix](viewers.md), run `make viewers` by hand. It needs Poppler and the development dependencies from [setup](dev_intro.md#setup). Run `make check-zlib` first and use the same environment as for tests. The [tested renderers](#tested-renderers) used pypdfium2 5.15.2 and PyMuPDF 1.28.2, and the image field and digital signature results list their own versions.

```shell
make viewers
```

Keep Python's assertions on. The script prints the engine versions and writes to a new `temp/viewers-*` directory. It leaves the sample PDFs alone. `make clean-temp` removes all viewer runs along with the other temporary output. CI doesn't run these checks.

1. **Check the filled fields.** Each PNG in the top directory shows the same area of the accompanying PDF in five rows at 144 dpi. Compare them with the [filled field results](#filled-fields). The suffixes `default`, `need` and `generated` correspond to the three [appearance settings](basic.md#handling-appearance-streams). Look for the displayed dropdown label, the weight and slant of the font, the second line, alignment and comb spacing. Compare `existing` on page 1 with `untouched` on page 2. The script checks that the supplied values survive reopening and that the output passes `assert_valid_appearances`.
2. **Check printing.** In `visibility`, the labels are part of the page. Look below each label for the field value, and expect `not on screen` only in the two print rows. Check every print row yourself: the script reports a PDFium screen and print difference only when the page sizes differ or a pixel's grayscale difference reaches 64 out of 255, which can miss light colors, such as a yellow fill disappearing in print. To check how `pdftocairo -pdf` handles fractional page sizes, compare `korean-default.pdf` with a copy whose page size is 595 × 842 points, rendering each before and after printing with `pdftoppm -r 144`.
3. **Check [malformed appearances](#missing-or-invalid-appearances).** Compare each `input` with the three outputs on page 2. For example, `states-Missing-input.pdf` has no normal appearance for the text field and selects a nonexistent checkbox state. In the default output, expect `test2` and a checked box in every row. Some renderers report errors for the malformed inputs or the invalid font reference in `ko.pdf`.
4. **Check [image fields](#image-fields).** Each PNG in `images/` shows one fill of an [image field](fill.md#fill-image-field) on its page, with a column for each appearance setting. Before rendering, the script checks each PDF as the tests do.
    * **Rows:** The `Expected` row paints the image file where it belongs, two points inside a button's edges over its background, or over the whole field on the page. The next rows are Poppler, PDFium and MuPDF on screen and Poppler and PDFium in print. In the last three rows the engines hide annotations, so a button should disappear and a drawn image should remain.
    * **`images.txt`:** It gives each row's average difference from `Expected` inside the fields, from 0 to 255. The exceptions are a button's hidden rows, which are compared with the page without the button, so 0 means that the button disappeared. It also lists the rows that changed any pixel outside the pixels the fields touch.
    * **`acrobat`:** It shows `scenario/issues/PPF-2345.pdf`, which Acrobat saved after importing `sample_png_image.png`.
5. **Check [digital signatures](#digital-signatures).** This step needs OpenSSL 3 or later. If `openssl` is another version, such as LibreSSL on macOS, set `PYPDFFORM_OPENSSL` to the path of OpenSSL 3. `signatures/` holds PDFs signed with disposable RSA-2048 IDs, which the script makes and deletes.
    * **Checks:** The script signs with Python and the CLI, by default and with generated appearances, and checks each result three ways: as the tests do, with Poppler's `pdfsig -nocert` and with `openssl cms -verify`. It checks again after `write()`, after `read()` following `CacheControl.clear()`, and after reopening in each mode, and checks that changing one byte of the header fails all three. The field must show the signer's name and the time in `/M`, and the CMS signing time and `pdfsig` must show the same time.
    * **`signatures.txt`:** It records each signature, what it covers, its font size and whether its text fits, and the errors for forms that can't be signed.
    * **PNGs:** They have the rows of `images/`. A signature should show on screen and in print, and disappear in the hidden rows, where 0 means the field looks as in the first column. A drawn image should stay in the hidden rows. In `signed.png`, `acrobat` shows `scenario/issues/PPF-2388.pdf`, which Acrobat signed.
6. **Review the corpus.** For each sample, `corpus.txt` lists the one-based pages whose screen pixels changed after `PdfWrapper(source).read()` at 72 dpi in each engine. This comparison has no threshold. Review the paired images under `changes/`. An empty list means the pixels matched. Both images can still have the same defect.

The table lists every difference across the 77 pages of the 43 samples on Linux at `a730e652`.

| Renderer | Pages that changed after writing |
| --- | --- |
| Poppler | None |
| PDFium | Page 1 of `sample_template_sejda.pdf` lost a field outline. All three pages of `widget/sample_template_with_cmyk_color.pdf` gained checkbox outlines and page 1 gained a colored field. |
| MuPDF | Values appeared on page 1 of `dropdown/test_dropdown_one.pdf` and `dropdown/test_dropdown_two.pdf` and on all three pages of `test_fill.pdf`. These inputs have strings where appearance dictionaries belong. |

Record the operating system, engine versions, fonts and any differences when updating the matrix. This run used Liberation, URW Base 35 and Noto CJK with Fontconfig. PDFium used its own default font search. The separate Korean font check supplied the Noto CJK directory through PDFium's `m_pUserFontPaths`. The script leaves that setting alone.

#### Tested renderers

These checks ran on Linux with PyPDFForm 7.1.0 on December 12, 2026. The results cover all three [appearance settings](basic.md#handling-appearance-streams) unless stated otherwise.

| Renderer | Screen | Print |
| --- | --- | --- |
| Poppler 26.12.0 | Tested with `pdftoppm` | Tested by printing to PDF with `pdftocairo -pdf` and rendering that PDF with `pdftoppm` |
| PDFium 159.0.8149.0 | Tested with form drawing enabled | Tested by flattening with `FLAT_PRINT`, reloading the page and rendering with `FPDF_PRINTING` |
| MuPDF 1.28.2 | Tested with PyMuPDF | Unverified |
| Apple CoreGraphics | Unverified on this version. An earlier check with `sips` showed only one line of a multiline field. | Unverified |
| Adobe Acrobat and Reader | Unverified | Unverified |

* **Tested** means the output was rendered and inspected. A tested renderer can still display a field incorrectly.
* **Unverified** means the path was not checked on this version. This includes browser viewers, interactive editing and physical printers.

#### Filled fields

| Sample | Poppler | PDFium | MuPDF |
| --- | --- | --- | --- |
| `café naïve` | Both accents | Both accents | Both accents |
| Liberation Serif Bold Italic | Bold italic | Bold italic | Substituted a plain font unless PyPDFForm generated the appearance |
| Two lines at automatic font size | Both lines | Both lines | Clipped the second line |
| Centered and right-aligned text | Correct alignment | Correct alignment | Correct alignment |
| Six comb cells | One letter per cell | One letter per cell | One letter per cell |
| Dropdown labeled `Grape` with export value `G` | `Grape` | `Grape` | `G` |
| New centered field with a blue border and yellow background | Kept both colors and centered the text | Same | Same |
| Replaced `test` with `new` on page 1, left `test2` on page 2 | Both values correct | Both values correct | Both values correct |
| Checked boxes on pages 1 and 2 | Lost the border with `need_appearances=True` | Kept the border | Kept the border |
| `한국` and `홍길동` in `ko.pdf` | Both blank | Both blank until PDFium could find a Korean font | Both visible |

With `generate_appearance_streams=True`, MuPDF showed the registered bold italic font in the left-aligned field. Centering the same field left it without an appearance, so MuPDF used a plain font again.

The Korean sample has an invalid font reference in its default appearance (`Courier 12 Tf`). Poppler reported a font error. In a separate check, giving PDFium a path to Noto CJK made both values visible on screen and after flattening for print. Results depend on the form and available fonts.

#### Screen and print differences

* Poppler and PDFium both showed the field marked **NoView** and **Print** only in print.
* On pages with fractional dimensions in points, `pdftocairo -pdf` can shift the content slightly. The shift in `ko.pdf` disappeared when the page size changed from 595.2 × 841.92 to 595 × 842 points.
* The hidden text and checked box in the visibility sample stayed hidden in every tested path.

#### Missing or invalid appearances

These cases use page 2 of `sample_template_filled.pdf`. The text field contains `test2`. The checkbox has a value of `/Yes` in every row of the table. Its appearance dictionary (`/AP`) normally contains drawings for its on and off states under `/N`. The appearance state (`/AS`) selects one. An empty box has an outline. A blank result has neither a check nor an outline.

| Input before PyPDFForm reads it | Poppler | PDFium | MuPDF |
| --- | --- | --- | --- |
| Text field with no `/N` in `/AP` | Blank | Blank | `test2` |
| Checkbox with states and an unknown `/AS` | Check without border | Empty box on screen, blank in print | Checked box |
| Checkbox with states and no `/AS` | Empty box | Empty box | Empty box |
| Checkbox with no `/N` and `/AS /Yes` | Blank | Empty box on screen, blank in print | Checked box |
| Checkbox with no `/AP` and `/AS /Yes` | Check without border | Checked box | Checked box |
| Checkbox with no `/AP` and an unknown `/AS` | Check without border | Empty box on screen, blank in print | Checked box |
| Checkbox with neither `/AP` nor `/AS` | Blank | Empty box | Empty box |

After `PdfWrapper(...).read()`:

* All three renderers showed `test2`.
* With both checkbox states and an unknown `/AS`, all three showed a check. Poppler omitted the border with `need_appearances=True`.
* With no `/AP`, `/V /Yes` and `/AS /Missing`, all three modes write `/AS /Yes` since the [fix for #2239](https://github.com/chinapandaman/PyPDFForm/issues/2239). The result matched the row with no `/AP` and `/AS /Yes`, including a checked box in PDFium on screen and in print.
* In a separate check with the custom value `/On` and no `/AP`, all three modes wrote `/V /On` and `/AS /On`. PDFium still showed an empty box on screen and nothing in print. Poppler and MuPDF showed a check.
* With no `/AS`, the output had no `/AP`, and no renderer drew a check.
* With no `/N` and `/AS /Yes`, the output looked like the row with no `/AP` and `/AS /Yes`.

#### Image fields

These checks ran on macOS 26.7.5 with PyPDFForm at `2f39c46d` and the changes of [#2367](https://github.com/chinapandaman/PyPDFForm/pull/2367) on December 25, 2026, with Poppler 26.12.0, PDFium 161.0.8216.0 (pypdfium2 5.16.0) and MuPDF 1.28.2 (PyMuPDF 1.28.2). Apple CoreGraphics was checked separately, by rendering page 1 at 72 dpi with `sips`. The maintainer checked Adobe Acrobat 26.003.22210 by hand on the same Mac.

| Field | Poppler | PDFium | MuPDF | CoreGraphics | Acrobat |
| --- | --- | --- | --- | --- | --- |
| Button by default and with `generate_appearance_streams=True` | Image | Image | Image | Image | Image |
| Button with `need_appearances=True` | Background and border only | Image, drawn by PDFium | Empty field with a border | Image | Image |
| Image drawn with `draw_on_page`, in every mode | Image | Image | Image | Image | Not checked |

* The fills stretched the gradient, kept its proportions, used `sample_transparent_png.png` and refilled the field with `vertical_image.jpg` after reopening. They also filled Acrobat's save, the copy that a merge names `image_1-1`, one field with widgets of two sizes, and a field created with a border and no background, over the page's text. The drawn image was stretched and kept its proportions.
* In default and generated modes, each screen and print row differed from `Expected` by at most 3.0 out of 255 for the photo and 1.0 for the others. No pixel outside the fields changed. Acrobat's save showed the gradient without its transparency, as expected, within 1.2.
* With annotations hidden, every button disappeared in all three engines and every mode, within 0.2 of the page without it. Every drawn image remained, within 0.7 of `Expected`.
* With `need_appearances=True`, PDFium drew the icon itself, about one point inside the field's edges instead of two. It centered an image that keeps its proportions because the icon fit (`/MK/IF`) gives the alignment `/A [0.5 0.5]`. Without `/A`, PDFium put the image in the lower-left corner, though the default is the center. CoreGraphics drew the stored appearance in every mode.
* In Acrobat, the three button fills showed the image normally, under the pointer and while pressed. Clicking the field imported `vertical_image.jpg`, which stayed after saving and reopening. The import replaced only the clicked copy in the copy that a merge names `image_1-1` and in `ImageSign-1` of `560.pdf` merged with itself. It also worked on Acrobat's save after PyPDFForm refilled it with `sample_transparent_png.png`. A read-only button didn't react. PyPDFForm read each save as an image field with Acrobat's icon and filled it again. Acrobat removed `/NeedAppearances` when it saved. Whether Acrobat highlighted fields wasn't recorded.
* Acrobat's imports into a 3 pt solid border and into 1 pt and 2 pt beveled and inset borders placed the picture as PyPDFForm does. The picture starts twice the border width inside the edges, or four times for beveled and inset borders. Acrobat darkened the lower right edge of a beveled border by taking 0.25 from each part of the background. In Poppler, the borders of PyPDFForm's fills matched Acrobat's saves within 1 out of 255. Dashed and underlined borders weren't compared, and neither were beveled borders without a background or with a CMYK one.
* Poppler and PDFium showed the same picture in print as on screen. MuPDF print, printing from Acrobat, browser viewers and editing in other viewers were unverified.

#### Digital signatures

These checks ran on macOS 26.7.5 with PyPDFForm at `a436c5a1` and the changes for [#2393](https://github.com/chinapandaman/PyPDFForm/issues/2393), last on December 30, 2026. They used Poppler 26.12.0, including `pdfsig`, PDFium 161.0.8216.0 (pypdfium2 5.16.1), MuPDF 1.28.7 (PyMuPDF 2.3), OpenSSL 3.5.10, pyHanko 0.38.2 and cryptography 51.0.1. The signature checks also passed in the development container, with Poppler 25.03.0. Each rendering showed the page with the signature field: page 1, or page 5, which has `Signature17`, for `sample_template_with_full_key.pdf`. The maintainer checked Adobe Acrobat 26.003.22210 by hand on the same Mac.

| Field | Poppler | PDFium | MuPDF |
| --- | --- | --- | --- |
| Signed field, on screen | Name and time | Name and time | Name and time |
| Signed field, in print | Name and time | Name and time | Unverified |
| Signed field, annotations hidden | Hidden | Hidden | Hidden |
| Unsigned signature field | Its border | Its border | An orange `SIGN` tag instead of its border |
| Image drawn with `draw_on_page`, annotations shown or hidden | Image, with rougher edges | Image | Image |

Validators:

* Every signature passed the tests' checks, `pdfsig` (`Signature is Valid.` and `Total document signed`) and OpenSSL, with the same signer. This covered the Python and CLI examples, by default and with generated appearances, filling only the signature and filling text too in `sample_template_with_full_key.pdf`, signing it after reopening a generated fill, `sample_template_filled.pdf` and `scenario/issues/PPF-1162.pdf` with a signature field added, and Acrobat's signature.
* `write()`, `read()` after clearing the caches and reopening in every mode gave the same bytes.
* With `%PDF-1.5` in place of `%PDF-1.6`, the tests' check failed, `pdfsig` reported `Digest Mismatch.` and OpenSSL exited with status 4. `pdfsig` exited with status 1 for it in Poppler 26.12.0 and 0 in 25.03.0.
* `pdfsig` printed `NSS_Init failed` in every run, which didn't change its results.
* The field, `/M`, the CMS signing time and `pdfsig` showed the same time. Acrobat's signature has no CMS signing time, and `pdfsig` showed its `/M`.
* PPF-1162's form lists widgets of pages the sample doesn't have, so the tests' check of the signed widget's structure doesn't apply to it. Its other checks passed.

Appearance:

* A 64-character name fit the template's field at 5.46 pt and the field of `sample_template_with_signature_overlap.pdf` at 4.23 pt. In a new 120 × 30 point field, it reached the 4 pt minimum and was clipped 35.5 points past the field's edge in every engine. `Zoë Ångström-Müller` showed at 11.77 pt. A Chinese name, which the appearance's Helvetica can't show, left `Digitally signed` without a name. The text starts two points inside a 1 pt border. The overlap sample's field has no background, so the page's text showed through it.
* Every signed widget kept Print and gained Locked (flags 132). With annotations hidden, every signature disappeared in every engine. No pixel outside the fields changed.
* Images drawn with `draw_on_page` stayed with annotations hidden, in every mode. PDFium and MuPDF were within 0.3 out of 255 of the expected picture, and Poppler within 3.9 when the image kept its proportions and 7.3 when it was stretched, because Poppler drew the handwriting's soft edges more roughly. Over the overlap sample's text, all three were within 2.6 to 6.4.

Errors:

* In Python and with the CLI, signing raised `InvalidOperationError` or exited with status 2, with the messages of [Appearance streams for signing](fill.md#appearance-streams-for-signing). This happened with `need_appearances=True` or `--need-appearances`, for PPF-1162 by default, which kept `/NeedAppearances` true, for a default fill with text values opened again by default, and for centered text with generated appearances. The CLI centered the text with `pypdfform update field`. With generated appearances, PPF-1162 lost `/NeedAppearances` and was signed. An image given as a digital ID raised `InvalidInputError`, or exit status 2, with a message that points to `draw_on_page`.

Adobe Acrobat:

* In Acrobat, the maintainer opened `python.pdf`, `cli.pdf`, `fill-and-sign.pdf`, `narrow-long.pdf`, `unshown.pdf` and `ppf-1162.pdf` from the run's `signatures/`. Their disposable signers weren't trusted, so Acrobat called each signature's validity `UNKNOWN`, and the banner said `At least one signature has problems.` Each signature panel showed the signer, the field and its page, revision 1 and the time the field shows. It said that the PDF had not been modified since the signature was applied, and listed no later changes. The panels showed the 64-character name and the Chinese name in full, and listed the PDF's unsigned signature fields. PPF-1162 looked the same as before signing.
* In Acrobat, `python-changed.pdf`, with `%PDF-1.5`, showed `At least one signature is invalid.` and `Document has been altered or corrupted since it was signed.` Acrobat's own signature, made with the maintainer's ID, showed `Signed and all signatures are valid.` and `Signature is LTV enabled`. The print preview of `Document and Markups` showed the signature. The verification settings weren't recorded.
* The maintainer signed with two digital IDs that Acrobat created, with cryptography 50.0.0 and 51.0.1, reading the password with `getpass`: the one that made Acrobat's signature, whose certificate has a negative 79-bit serial number, and a new one with a positive 79-bit serial number. Both loaded and signed with Python and the CLI, and their signatures passed the checks above, including the changed byte. cryptography warned about the negative serial number with both versions. Acrobat showed all four signatures it was given, Python with 50.0.0 and the CLI with 51.0.1 for each ID, as valid, signed by the current user and LTV enabled.

Several signers:

On January 1, 2027, the run signed both fields on page 5 of `sample_template_with_full_key.pdf` in one fill, in `signatures/batch-*.pdf`. Python signed `Signature17`, then `Signature19`, as the "Several Signers" example does. The CLI signed them in the opposite order. Python also signed a copy whose `Signature19` is a field with a separate widget.

* Each signature passed the tests' checks, `pdfsig` and OpenSSL with its own signer, and covered the PDF to the end of its revision. `pdfsig` said `Not total document signed` for the earlier signature and `Total document signed` for the later one. The field, `/M`, the CMS signing time and `pdfsig` showed the same time.
* pyHanko 0.38.3 found every signature intact and valid. It gave the revision after the earlier signature `FORM_FILLING`, except in the copy with the separate widget, as below, and gave the later one `NONE`.
* With `%PDF-1.5` in the header, both signatures failed every check. With a changed digit in the last trailer's file identifier, only the later one failed.
* Poppler, PDFium and MuPDF showed both signers and times on screen, Poppler and PDFium also in print, and hid both with annotations hidden. No pixel outside the fields changed.
* pyHanko's `validate_pdf_signature` doesn't accept every later revision, and gives the same verdict when pyHanko signs the second field itself. `tests/behavior/test_sign_revisions.py` checks each case:
    * **Tagged widgets.** The sample's structure tree refers to each widget from a `/K` array, which ISO 32000-1 (14.7.2) allows. pyHanko 0.38.3 gives the earlier signature the modification level `FORM_FILLING`, with only the later field changed. pyHanko 0.38.2, which the tests still support, gives it `OTHER`, with `docmdp_ok` false, since it explains a changed widget that the tree refers to only when the reference is a structure element's `/K` itself. A form without a structure tree, or with each reference as `/K` itself, gives `FORM_FILLING` on both.
    * **Separate widgets.** Both versions give `OTHER`, with `docmdp_ok` false, when the later field has a separate widget, a kid of the field, even without a structure tree. They approve the change to the field but not to its widget, through the field's `/Kids` or the page's `/Annots`. When that field is signed first, they give `FORM_FILLING`.
    * **Unlinking the sample's tree.** Remove the outline items' `/SE` too. With only the catalog's `/StructTreeRoot` gone, both versions give `OTHER`, and 0.38.2 takes minutes and gigabytes to list every path to the widget.
    * Acrobat reported no change after John Doe's signature on `Signature17` even when Jane Roe's later field, `Signature19`, had a separate widget, as below, so `OTHER` there is pyHanko's own verdict. pyHanko 0.38.3 or later stays the independent validator for the tagged sample.
* In Acrobat, the maintainer opened `batch-python.pdf`, `batch-cli.pdf`, `batch-separate-widget.pdf` and `batch-python-changed-last.pdf` from that run's `signatures/`, without saving them. Each signature panel listed the signatures as `Rev. 1` and `Rev. 2` in the order of signing, each with its signer and its field on page 5: John Doe's on `Signature17` first, except in the CLI's PDF, where Jane Roe's on `Signature19` came first. Acrobat didn't trust the disposable signers, so it called each signature's validity unknown, and the banner said `At least one signature has problems.` Every signature said `Document has not been modified since this signature was applied`, and no later changes were listed. The panel showed when Acrobat last checked each signature, not its signing time, which the fields showed as `pdfsig` did. In `batch-python-changed-last.pdf`, the banner said `At least one signature is invalid.`, Jane Roe's signature said `Document has been altered or corrupted since it was signed`, and John Doe's still said it hadn't been modified.

MuPDF print, printing from Acrobat, Acrobat with annotations hidden, Apple CoreGraphics, browser viewers and physical printers were unverified.

### Operation sequences

`tests/scenario/test_sequences.py` runs walks of fill, restyle, rename, merge, extract, remove and reopen on every corpus sample, so that each operation is followed by each operation once. Samples with a named hierarchy also run every walk with full names. Each step changes a model of what the PDF should contain, as the User Guide describes the operation. After every step, the wrapper, its reopened output and what `tests/support/corpus.py` reads from it must match the model, including encryption, and the output must still pass `assert_valid_appearances` and `assert_page_ownership` if the sample did. A failure names the step and the walk.

* A step that PyPDFForm rejects, such as renaming with full names, must raise the documented error and leave the PDF as it was.
* A step with nothing to act on, such as restyling a form without text fields, changes nothing.
* A known defect is part of the model: `tests/support/sequences.py` expects what the defect does to the output, so the walk still checks every step. `KNOWN_DEFECTS` in `tests/scenario/test_sequences.py` lists the walks in which each defect shows, by issue. A walk fails if it shows other defects than the list says, or no longer shows a listed one, so the fix for a defect removes it from both files.

### Malformed and cyclic PDFs

On Linux, `tests/behavior/field_tree/test_isolated.py` runs selected cases again, each in a fresh Python process with limits on memory, file size and CPU time. The original tests still run on all platforms and count toward coverage. The extra runs omit coverage tracing, because on Python 3.12 tracing imports alone can exhaust the worker's CPU limit. To run just the isolated cases:

```shell
python -m pytest -v tests/behavior/field_tree/test_isolated.py
```

A timeout, crash, skipped case or failure to run the named test fails the check, and pytest shows the end of the worker's log. The worker sets its resource limits in `tests/support/isolated.py`, and `tests/behavior/field_tree/test_isolated.py` stops it after 30 seconds. These limits apply only to these runs.

To add a case, use its full test ID from `python -m pytest --collect-only -q`, including the parameters in brackets. Pick one small, deterministic case with assertions about the result or the expected error. Update the ID if the original test is renamed.

### Reviewing a fixture change

1. Compare the proposal with its base revision. Read the operation and its documented behavior first. List the fields, values and objects that should change and what should stay the same. For a new input, check the source and permission to redistribute it. For a synthetic input, review the builder too.
2. Inspect the proposed PDF and the old one, if any, independently of the code that produced the expectation. For a [corpus](#corpus) entry, use pypdf to check the values recorded by pikepdf. For an [expected PDF](#comparing-with-expected-pdfs), use pikepdf to inspect the output of the test that owns it. Follow the form's `/Fields` and the pages' `/Annots`, including inherited values, hidden fields and unrelated annotations. Check that each widget's `/AS` selects the intended state in `/AP/N` when it has appearance states. Compare references within each file, since object numbers can change between files.
3. Run the owning test and its [behavior tests](#where-tests-go) without regenerating anything. For a corpus change, run `python -m pytest tests/scenario/test_corpus.py tests/scenario/test_sequences.py`. Check the results against the changes you listed. Report any unexplained difference before accepting the fixture.
4. For a visible change, have the maintainer compare the same pages before and after in the same viewer, including unaffected fields. Check the displayed values, fonts, clipping and checkbox states. For an expected PDF, the maintainer can use `make compare-pdf-diffs` with the **old** expected files and the proposed code in a separate checkout. Record the viewer and version, pages checked and findings in the pull request.

This example checks `applicant.signed_on` in the hierarchy sample independently of the corpus reader.

```python
from pypdf import PdfReader

reader = PdfReader("pdf_samples/input/corpus/deep_hierarchy.pdf")
for number, page in enumerate(reader.pages, 1):
    for ref in page["/Annots"]:
        field = ref.get_object()["/Parent"]
        if field["/T"] == "signed_on":
            print(
                number,
                ref.idnum,
                field.indirect_reference.idnum,
                field["/Parent"]["/T"],
                field["/V"],
            )
```

Expect one line per page. The widget numbers differ, the field number is the same, and both lines end in `applicant 2026-12-11`. That accounts for one field on pages 0 and 1 in the manifest, which numbers pages from zero.

## Expected PDF environment

Most tests compare the PDF they generate with an expected PDF in `pdf_samples/expected/`, using the [`expect_pdf`](#comparing-with-expected-pdfs) fixture. The bytes of a PDF can depend on:

* The zlib library Python uses. Expected PDFs are generated with standard zlib. Python builds that use zlib-ng, such as Python 3.14 and later on Windows, compress some streams to different bytes. `expect_pdf` compares the bytes only with standard zlib.
* The installed versions of PyPDFForm's dependencies, and of the qpdf library pikepdf uses.

PyPDFForm doesn't pin its dependencies. Any version in its dependency ranges is supported, and with standard zlib the expected PDFs are the same on Linux, macOS, and Windows, for every supported Python version, and for both the newest and lowest dependency versions.

`pdf_samples/fixture_environment.json` records the environment the expected PDFs were last regenerated in. Regenerating them in place, for example with `make generate-new-pdf-samples` or `update` in the development container, rewrites this file, so commit it with the regenerated PDFs. Regenerating in place stops with an error when Python uses zlib-ng.

Regenerating in place runs one test at a time, because some tests read expected PDFs that other tests write, and stops with an error under `-n`. Regenerating into another directory, as `make compare-pdf-diffs` does, runs in parallel. `make compare-pdf-diffs` fails when tests fail but no regenerated PDF differs from its expected PDF.

To compare the PDFs in two git revisions instead, such as two release tags, pass `BEFORE` and `AFTER`. Without `AFTER`, the PDFs in `BEFORE` are compared with the working tree, including uncommitted and untracked files. Neither runs tests:

```shell
make compare-pdf-diffs BEFORE=v7.1.0 AFTER=v7.2.0
make compare-pdf-diffs BEFORE=v7.2.0
```

A renamed PDF is shown only if its bytes changed. Added and deleted PDFs are listed at the end, but not opened. `make compare-pdf-diffs-acrobat` takes the same parameters and opens the PDFs in Adobe Acrobat.

Each test run prints the current environment and any differences from the record at the top of its output, for example:

```
differs from pdf_samples/fixture_environment.json: pypdf 6.22.0 (recorded 6.21.4)
```

If byte comparisons fail without a code change, check these differences first. A newer dependency version that changes the bytes needs regenerated expected PDFs. To reproduce the recorded bytes, install the recorded versions into a separate virtual environment, for example `uv pip install pypdf==6.21.4`.

### Comparing with expected PDFs

A test compares its PDF with an expected PDF using the `expect_pdf` fixture, implemented in `tests/support/snapshots.py`:

```python
def test_fill_font_color(sample_template_with_font_colors, expect_pdf):
    obj = PdfWrapper(sample_template_with_font_colors).fill(...)

    expect_pdf(obj.read())
```

On every platform, `expect_pdf` checks that both PDFs have the same version, trailer and objects, comparing each stream after decompressing it and ignoring each stream's `/Length` and the trailer's `/ID`. With standard zlib, it also compares the bytes.

Each test owns at most one expected PDF, the one [named after it](#sample-pdfs), here `pdf_samples/expected/snapshots/test_fill/test_fill_font_color.pdf`. Regenerating writes the test's PDF there, even when the comparison fails or the file doesn't exist yet. Other tests, and the owner's other outputs, compare with it using `same_as`, which never regenerates it:

```python
expected_path = os.path.join(
    expected_pdfs, "doc_examples", "lib", "test_fill", "test_fill_text_check.pdf"
)
expect_pdf(actual, same_as=expected_path)
```

When such a comparison fails, regenerating into another directory writes the PDF as `same_as/<test>/<expected PDF>`, so `make compare-pdf-diffs` shows it next to the expected PDF.

The README's example compares with `docs/pdfs/sample_filled.pdf`, which the documentation links to, so it passes that path: `expect_pdf(filled.read(), expected_path)`. Only an expected PDF in `docs/` takes a path.

The run ends with exit status 4 and lists the files when:

* two tests own the same expected PDF, counting paths that differ only in case as the same, or
* a run of all of `tests/` with no failures and nothing left out, such as by `-k` or `--lf`, finds a file in `pdf_samples/expected/` without an owner whose path matches it exactly, including case. A skipped test still owns its expected PDFs.

On a filesystem that ignores case, regenerating an expected PDF after renaming its test keeps the file's old case, so rename the file with `git mv`.

Some PDFs can't be compared byte for byte. Pass one of these options:

| Option | For | Comparison |
| --- | --- | --- |
| `timestamped=True` | A PDF created from a blank page, which holds the time it was created | Ignores `/CreationDate` and `/ModDate`. With standard zlib, compares only the length of the bytes. Regenerates only when the comparison fails. |
| `encrypted=True` | Output of an AES-encrypted input, whose bytes change on every run | Compares the objects after decrypting them. With standard zlib, compares only the length of the bytes. Regenerates only when the comparison fails. |
| `length_only=True` | With `same_as`, a PDF made by several CLI commands, whose objects can be numbered differently from the library test's | With standard zlib, compares only the length of the bytes |

Every test that uses `expect_pdf` gets the `snapshot` marker, so `pytest -m snapshot` runs only the tests that compare with an expected PDF. `make generate-new-pdf-samples` and `make compare-pdf-diffs` run the tests marked `snapshot and not cli_test`.

### Lowest dependency versions

The nightly build also runs every test, including byte comparisons, with the lowest version of each direct dependency on the oldest and newest supported Python versions. Expected PDFs must stay the same on these versions. If a newer version of a dependency changes the bytes, raise that dependency's minimum version to one that produces the regenerated expected PDFs.

To run the tests with the lowest versions locally, install them into a separate virtual environment:

```shell
uv pip install --resolution=lowest-direct -r pyproject.toml --all-extras
```

### Latest release

The nightly build also checks that new dependency versions don't change the PDFs the latest release makes. It installs the release from PyPI with the newest dependency versions and runs the release's tests, except the CLI tests, against `pdf_samples` on `master`. So regenerating expected PDFs on `master` for a new dependency version makes the check pass again without a release.

A change on `master` that regenerates expected PDFs makes them differ from what the release makes. So the tests that fail run again against the release's own `pdf_samples`, and the check passes if they pass there. The run summary lists these tests. If a new dependency version also changes the PDF of such a test, the check fails until the next release.

## Generate coverage report

To generate a test coverage report, run:

=== "Virtual Environment"
    ```shell
    coverage erase && coverage run -m pytest -n auto && coverage combine && coverage html
    ```

    View the coverage report by opening `htmlcov/index.html` in a browser.
=== "Development Container"
    ```shell
    coverage
    ```

    View the coverage report at [http://localhost:8000/htmlcov/index.html](http://localhost:8000/htmlcov/index.html).

## Test breakdown

=== "Library"
    Most library tests in `tests/snapshots/` generate a PDF with PyPDFForm and compare it with the expected PDF named after the test. For example, in `tests/snapshots/test_fill.py`:

    ```python
    def test_uncheck_checkbox(pdf_samples, expect_pdf):
        obj = PdfWrapper(os.path.join(pdf_samples, "sample_template_filled.pdf")).fill(
            {"check": False, "check_2": False, "check_3": False},
        )

        expect_pdf(obj.read())
    ```

    The test fills `sample_template_filled.pdf` from `pdf_samples/input/`. `expect_pdf` compares the result with `pdf_samples/expected/snapshots/test_fill/test_uncheck_checkbox.pdf` and records it, so that regenerating expected PDFs can write it.

=== "CLI"
    Most CLI tests write the command's input to `tmp_path`, invoke the command with a `CliRunner` from `typer.testing` and compare the PDF it writes with an expected PDF. Mark them with `@pytest.mark.cli_test`:

    ```python
    import os

    import pytest
    import yaml
    from typer.testing import CliRunner

    from PyPDFForm._cli.root import cli_app

    runner = CliRunner()


    @pytest.mark.cli_test
    def test_fill(pdf_samples, expected_pdfs, tmp_path, expect_pdf):
        expected_path = os.path.join(
            expected_pdfs, "doc_examples", "lib", "test_fill", "test_fill_text_check.pdf"
        )
        input_path = os.path.join(tmp_path, "input.yaml")
        output_path = os.path.join(tmp_path, "output.pdf")
        fill_data = {
            "test": "test_1",
            "check": True,
            "test_2": "test_2",
            "check_2": False,
            "test_3": "test_3",
            "check_3": True,
        }

        with open(input_path, "w") as f:
            yaml.safe_dump(fill_data, f)

        result = runner.invoke(
            cli_app,
            [
                "fill",
                os.path.join(pdf_samples, "sample_template.pdf"),
                "-f",
                input_path,
                "-o",
                output_path,
            ],
        )
        assert result.exit_code == 0

        with open(output_path, "rb") as f:
            expect_pdf(f.read(), same_as=expected_path)
    ```

    The expected PDF belongs to the library test `tests/doc_examples/lib/test_fill.py::test_fill_text_check`, so the CLI test compares with it through `same_as` and never regenerates it.
