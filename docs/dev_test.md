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

The tests run in parallel with [pytest-xdist](https://pytest-xdist.readthedocs.io/): `-n auto` starts one worker per CPU. Coverage measures each worker in its own data file, and `coverage combine` merges them before the report. `coverage erase` first removes data left by an earlier run, which would otherwise be merged in. Without `-n`, pytest runs the tests one at a time, which suits running a single test or using a debugger such as `pudb` or `--pdb`.

Runs start the tests marked `@pytest.mark.slow` first, so that a parallel run doesn't wait for a slow test that started last. Mark a test that takes several seconds, such as `test_bulk_create_fields_stress_max`. Regenerating expected PDFs in place keeps the order the tests are collected in.

## Adding tests

Add only the tests needed to cover the changed behavior and maintain 100% coverage. Follow the [placement rule](#where-tests-go): extend the module it names, or create that module if it doesn't exist yet. Consult the maintainer before creating a new directory.

Leave expected PDF sample regeneration and visual regression comparison to the maintainer unless they explicitly delegate these tasks.

### Where tests go

The tests are in these directories under `tests/`:

| Directory | Tests |
| --- | --- |
| `doc_examples/lib/`, `doc_examples/cli/` | The snippets of the User Guide |
| `scenario/` | Reproductions of issues, and tests of PDFs made by third-party tools or found online |
| `snapshots/` | Library tests that only compare with an expected PDF |
| `behavior/` | Other library tests |
| `behavior/field_tree/` | Library tests of field hierarchies, such as inherited, malformed, and cyclic ones, that aren't tied to one operation |
| `cli/` | Tests of CLI-only behavior, such as errors and the entry point |

To place a test:

1. A test of a User Guide snippet goes in `doc_examples/lib/` or `doc_examples/cli/`, in the module named after the page.
2. A test that reproduces an issue, or uses a PDF made by a third-party tool or found online, goes in `scenario/`.
3. Any other test that compares with an expected PDF goes in `snapshots/`. Other library tests go in `behavior/`, and tests of CLI-only behavior go in `cli/`.
4. Modules are named after User Guide pages, such as `test_fill.py` and `test_style.py`. A module longer than about 800 lines is split by operation, the way `behavior/` splits the Utils page into `test_pages.py`, `test_page_list.py`, `test_merge.py`, `test_merge_scripts.py`, `test_merge_versions.py`, `test_slices.py`, and `test_version.py`. Tests of PDF field structure that isn't tied to one operation go in `behavior/field_tree/`.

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
* `expected/` has the expected PDFs, each named after the test that owns it: `expected/<directory under tests>/<module>/<test>.pdf`. For example, `tests/snapshots/test_fill.py::test_fill_sejda` owns `expected/snapshots/test_fill/test_fill_sejda.pdf`. A parametrized test adds its parameter ID, as in `<test>-<ID>.pdf`. The ID keeps lowercase letters, digits, `_`, `.`, and `-`, and writes any other character as `~` and its UTF-8 bytes in hexadecimal, so `ids=["A", "a b"]` gives `<test>-~41.pdf` and `<test>-a~20b.pdf`. That way, different IDs get different files, also on filesystems that ignore case. The `expected_pdfs` fixture is this directory.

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
3. Run `make corpus`. It builds the synthetic samples, writing one only when its content or encryption changed or its owner password no longer opens it, and rewrites `features` and `read` for every sample.
4. Check the new entry against the PDF before committing it. A value that PyPDFForm reads differently is a finding, not a reason to change the entry.

`tests/scenario/test_corpus.py` checks that:

* `corpus.json` lists every synthetic sample.
* Each entry is what `tests/support/corpus.py` reads now.
* Each `owner_password` opens its sample as its owner.
* PyPDFForm reads every recorded field, with and without full names.
* Extracting a page raises exactly for the recorded pages.

### Checking viewers

To repeat the checks in the [viewer and renderer matrix](viewers.md), run `make viewers` by hand. It needs Poppler's `pdftoppm` and `pdftocairo` on your path and two optional Python packages. After [setup](dev_intro.md#setup), run `make check-zlib` and use the same environment as for tests. These are the package versions used for the published results.

=== "Virtual Environment"
    ```shell
    uv pip install pypdfium2==5.15.2 PyMuPDF==1.28.2
    make viewers
    ```
=== "Development Container"
    ```shell
    sudo uv pip install --system pypdfium2==5.15.2 PyMuPDF==1.28.2
    make viewers
    ```

Keep Python's assertions on. The script prints the engine versions and writes to a new `temp/viewers-*` directory. It leaves the sample PDFs alone. `make clean-temp` removes all viewer runs along with the other temporary output. CI doesn't run these checks.

1. **Check the filled fields.** Each PNG in the top directory shows the same area of the accompanying PDF in five rows at 144 dpi. Compare them with the [filled field results](#filled-fields). The suffixes `default`, `need` and `generated` correspond to the three [appearance settings](basic.md#handling-appearance-streams). Look for the displayed dropdown label, the weight and slant of the font, the second line, alignment and comb spacing. Compare `existing` on page 1 with `untouched` on page 2. The script checks that the supplied values survive reopening and that the output passes `assert_valid_appearances`.
2. **Check printing.** In `visibility`, the labels are part of the page. Look below each label for the field value. Expect `not on screen` only in the two print rows. PDFium flattens the page with `FLAT_PRINT` and reloads it before rendering. The bitmap print flag alone skips the print-only field. To filter out small antialiasing differences, the script reports a PDFium screen and print difference when the page sizes differ or any pixel in the grayscale difference image reaches 64 out of 255. Check every print row because the threshold can miss changes in light colors, such as a yellow fill disappearing in print. To check how `pdftocairo -pdf` handles fractional page sizes, compare `korean-default.pdf` with a copy whose page size is 595 × 842 points. Render each before and after printing with `pdftoppm -r 144`.
3. **Check [malformed appearances](#missing-or-invalid-appearances).** Compare each `input` with the three outputs on page 2. For example, `states-Missing-input.pdf` has no normal appearance for the text field and selects a nonexistent checkbox state. In the default output, expect `test2` and a checked box in every row. Some renderers report errors for the malformed inputs or the invalid font reference in `ko.pdf`.
4. **Review the corpus.** For each sample, `corpus.txt` lists the one-based pages whose screen pixels changed after `PdfWrapper(source).read()` at 72 dpi in each engine. This comparison has no threshold. Review the paired images under `changes/`. An empty list means the pixels matched. Both images can still have the same defect.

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

In a separate check for [#2302](https://github.com/chinapandaman/PyPDFForm/issues/2302), a password field filled with `secret` had no appearance stream. Poppler and PDFium showed `******`. MuPDF showed `secret` and included it in extracted text.

With `generate_appearance_streams=True`, MuPDF showed the registered bold italic font in the left-aligned field. Centering the same field left it without an appearance, so MuPDF used a plain font again.

The MuPDF results for two lines and the dropdown are from before [#2286](https://github.com/chinapandaman/PyPDFForm/issues/2286). With `generate_appearance_streams=True`, PyPDFForm now draws both fields, and MuPDF 1.28.2 shows both lines and `Grape`.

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

After `PdfWrapper(...).read()`, all three renderers showed `test2`. When the checkbox had both states and an unknown `/AS`, all three showed a check. Poppler omitted the border with `need_appearances=True`.

With no `/AP`, `/V /Yes` and `/AS /Missing`, PyPDFForm 7.1.0 kept `/AS /Missing`. With the [fix for #2239](https://github.com/chinapandaman/PyPDFForm/issues/2239), all three modes wrote `/AS /Yes`. The result matched the row with no `/AP` and `/AS /Yes`, including a checked box in PDFium on screen and in print.

In a separate check with the custom value `/On` and no `/AP`, all three modes wrote `/V /On` and `/AS /On`. PDFium still showed an empty box on screen and nothing in print. Poppler and MuPDF showed a check.

With no `/AS`, the output had no `/AP` and no renderer drew a check. With no `/N` and `/AS /Yes`, the output looked like the row with no `/AP` and `/AS /Yes`.

### Operation sequences

`tests/scenario/test_sequences.py` runs seven walks of eight operations on every corpus sample. The operations are fill, restyle, rename, merge, extract, remove, and reopen, and together the walks have each operation followed by each operation once. Samples with a named hierarchy also run every walk with full names.

Each step changes a model of what the PDF should contain, as the User Guide describes the operation. A fill writes text in Latin, Korean, Chinese, and Japanese script in turn. A merge adds the sample's first page with fields, so the merge renames its fields. After every step:

* The wrapper and its reopened output read what the model says, and they have the same widgets and properties.
* What `tests/support/corpus.py` reads from the output is what the model says, including the other annotations, the fields without a widget, and the encryption. An encrypted output has the sample's encryption and permissions, and opens as its owner with the sample's `owner_password`, when it has one.
* The output still passes `assert_valid_appearances` and `assert_page_ownership` if the sample did.

A step that PyPDFForm rejects, such as renaming with full names, must raise the documented error and leave the PDF as it was. A step with nothing to act on, such as restyling a form without text fields, changes nothing. A failure names the step and the walk.

A known defect is part of the model: `tests/support/sequences.py` expects what the defect does to the output, so the walk still checks every step. `KNOWN_DEFECTS` in `tests/scenario/test_sequences.py` lists the walks in which each defect shows, by issue. A walk fails if it shows other defects than the list says, or if the output no longer shows the defect, as once it is fixed. The fix then removes the defect from both files.

### Malformed and cyclic PDFs

On Linux, `tests/behavior/field_tree/test_isolated.py` runs selected cases again, each in a fresh Python process. The original tests still run on all platforms and count toward coverage. The extra runs omit coverage tracing because on Python 3.12 tracing imports alone can exhaust the worker's CPU limit. Use this command from the repository root to run just the isolated cases.

```shell
python -m pytest -v tests/behavior/field_tree/test_isolated.py
```

The cases check that opening rejects invalid field flags, extraction handles a missing parent, and writing repairs invalid appearances. They also check removal under a self-reference, naming and filling under two parents that point to each other, and extraction from a three-field cycle. When an operation fails, the tests check the error and, for an open form, that the form is unchanged.

Before collecting the case or building its PDF, the worker limits itself to 512 MiB of address space and 8 MiB per file, including its log. At 10 seconds of CPU time, it dumps the stack and lets Linux terminate it with `SIGXCPU`. The hard limit is 12 CPU seconds. It keeps any tighter limits and disables core dumps. If the worker hangs, it dumps the stack after 25 seconds of elapsed time and the parent stops it after 30 seconds.

A timeout, crash, skipped case or failure to run the named test fails the check. On failure, pytest shows the last 8 KiB of `worker.log` from the test's temporary directory. These limits apply only to the extra runs.

To add a case, use the full test ID from `python -m pytest --collect-only -q`, including the parameters in brackets. Pick one small, deterministic case with assertions about the result or the expected error. Update the description of the cases above when the selection changes, and update the ID if the original test is renamed.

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

Regenerating expected PDFs in place runs one test at a time, because some tests read expected PDFs that other tests write. It stops with an error when pytest runs with `-n`. Regenerating them into another directory, as `make compare-pdf-diffs` does, runs in parallel. `make compare-pdf-diffs` fails when tests fail but no regenerated PDF differs from its expected PDF.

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

On every platform, the fixture checks that both PDFs have the same version, trailer, and objects, comparing each stream after decompressing it. It ignores each stream's `/Length` and the trailer's `/ID`. Python's zlib compresses some of the streams PyPDFForm writes, such as embedded fonts, drawn text and images, and created fields, so the fixture compares the bytes only with standard zlib.

The test owns the expected PDF [named after it](#sample-pdfs), here `pdf_samples/expected/snapshots/test_fill/test_fill_font_color.pdf`. Regenerating expected PDFs writes the test's PDF to that path, even when the comparison fails or the expected PDF doesn't exist yet. Each test owns at most one expected PDF, and each expected PDF has one owner. Other tests, and the owner's other outputs, compare with it using `same_as`, which never regenerates it:

```python
expected_path = os.path.join(
    expected_pdfs, "doc_examples", "lib", "test_fill", "test_fill_text_check.pdf"
)
expect_pdf(actual, same_as=expected_path)
```

When the comparison fails, regenerating expected PDFs into another directory writes the other test's PDF as `same_as/<test>/<expected PDF>`, so `make compare-pdf-diffs` shows it next to the expected PDF.

The README's example compares with `docs/pdfs/sample_filled.pdf`, which the documentation links to, so it passes that path: `expect_pdf(filled.read(), expected_path)`. Only an expected PDF in `docs/` takes a path.

If two tests own the same expected PDF, the run ends with exit status 4 and lists them, because the PDF written last would hide the other. Regenerating in place then leaves that expected PDF as it was, and also leaves `pdf_samples/fixture_environment.json` as it was if it wrote no other expected PDF. Paths that differ only in case count as the same, since some filesystems ignore case.

A run of the whole suite also checks that every file in `pdf_samples/expected/` has an owner whose path it matches exactly, including case. If one doesn't, for example because its test was renamed or removed, the run ends with exit status 4 and lists the file.

* The check runs only when no test failed and none was left out. So it doesn't run with paths other than `tests/`, or with `-k`, `-m`, `--deselect`, `--ignore`, `--lf`, or `--sw`.
* A skipped test, or a module skipped as a whole, still owns the expected PDFs named after it.
* A `test_Fill_sejda.pdf` left next to `test_fill_sejda.pdf` is reported. On a filesystem that ignores case, regenerating an expected PDF after renaming its test keeps the file's old case, so rename the file with `git mv`.
* A test whose expected PDF is missing fails, unless expected PDFs are being regenerated.

A PDF created from a blank page holds the time it was created. Pass `timestamped=True` for such a PDF. Its `/CreationDate` and `/ModDate` are then ignored, with standard zlib only the length of the bytes is compared, and it is regenerated only when the comparison fails.

PyPDFForm encrypts its output when the input is encrypted. With AES, the encrypted bytes change on every run. Pass `encrypted=True` for such a PDF. Its objects are still compared after they are decrypted, but with standard zlib only the length of the bytes is compared, and it is regenerated only when the comparison fails.

The CLI reopens a PDF between commands, so a PDF made by several commands can have its objects numbered differently from the library test's expected PDF. Pass `length_only=True` with `same_as` to compare only the length of the bytes, with standard zlib.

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

Although each PyPDFForm test is unique, most follow a general paradigm.

=== "Library"
    Most library tests in `tests/snapshots/` can be summarized in two steps:

    * Use PyPDFForm to generate a PDF from the test inputs.
    * Compare the PDF generated by the test with the expected PDF file named after the test.

    Consider this example test in `tests/snapshots/test_fill.py`:

    ```python
    def test_fill(pdf_samples, expect_pdf):
        obj = PdfWrapper(os.path.join(pdf_samples, "sample_template.pdf")).fill(
            {
                "test": "test_1",
                "check": True,
                "test_2": "test_2",
                "check_2": False,
                "test_3": "test_3",
                "check_3": True,
            },
        )

        expect_pdf(obj.read())
    ```

    The test starts by filling `sample_template.pdf` from `pdf_samples/input/` with a data dictionary using `PdfWrapper`:

    ```python
    obj = PdfWrapper(os.path.join(pdf_samples, "sample_template.pdf")).fill(
        {
            "test": "test_1",
            "check": True,
            "test_2": "test_2",
            "check_2": False,
            "test_3": "test_3",
            "check_3": True,
        },
    )
    ```

    Finally, the test compares the generated PDF with its expected PDF, `pdf_samples/expected/snapshots/test_fill/test_fill.pdf`. `expect_pdf` also records the PDF, so that regenerating expected PDFs can write it:

    ```python
    expect_pdf(obj.read())
    ```

=== "CLI"
    Most CLI tests can be summarized in four steps:

    * Define the expected PDF file.
    * Write any input data required by the command to `tmp_path`.
    * Invoke the CLI command to generate a PDF from the test inputs.
    * Compare the PDF generated by the test with the expected PDF file.

    Consider this example test:

    ```python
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

    Mark CLI tests with `@pytest.mark.cli_test`. The `runner` is a `CliRunner` from
    `typer.testing`, and the command under test is the PyPDFForm CLI app:

    ```python
    import pytest
    import yaml
    from typer.testing import CliRunner

    from PyPDFForm.cli.root import cli_app

    runner = CliRunner()
    ```

    The test starts by defining the expected PDF path, the temporary YAML input path, and the output path. The expected PDF belongs to the library test `tests/doc_examples/lib/test_fill.py::test_fill_text_check`:

    ```python
    expected_path = os.path.join(
        expected_pdfs, "doc_examples", "lib", "test_fill", "test_fill_text_check.pdf"
    )
    input_path = os.path.join(tmp_path, "input.yaml")
    output_path = os.path.join(tmp_path, "output.pdf")
    ```

    The test then writes the fill dictionary to a YAML file in `tmp_path`:

    ```python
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
    ```

    Next, the test invokes the `fill` command against `sample_template.pdf` from `pdf_samples/input/`:

    ```python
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
    ```

    Finally, the test compares the PDF written by the command with the expected PDF. A library test owns this expected PDF, so the CLI test uses `same_as` and never regenerates it:

    ```python
    with open(output_path, "rb") as f:
        expect_pdf(f.read(), same_as=expected_path)
    ```
