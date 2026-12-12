# Viewer and renderer matrix

A field can hold the right value and still look blank or show different text. Try the filled PDF in the viewer your readers use. If they print it, check the printout too.

## Tested renderers

These checks ran on Linux with PyPDFForm 7.1.0 on December 12, 2026. The results cover all three [appearance settings](basic.md#handling-appearance-streams) unless stated otherwise.

| Renderer | Screen | Print |
| --- | --- | --- |
| Poppler 26.12.0 | Tested with `pdftoppm` | Tested by printing to PDF with `pdftocairo -pdf` and rendering that PDF with `pdftoppm` |
| PDFium 159.0.8149.0 | Tested with form drawing enabled | Tested by flattening with `FLAT_PRINT`, reloading the page and rendering with `FPDF_PRINTING` |
| MuPDF 1.28.2 | Tested with PyMuPDF | Unverified |
| Apple CoreGraphics | Unverified on this version. An earlier check with `sips` showed only one line of a multiline field. | Unverified |
| Adobe Acrobat and Reader | Unverified | Unverified |

* **Tested** means the output was rendered and inspected. A tested renderer can still display a field incorrectly.
* **Unsupported** means PyPDFForm writes no appearance for a field that uses the feature, even with `generate_appearance_streams=True`. The viewer draws the whole field.
* **Unverified** means the path was not checked on this version. This includes browser viewers, interactive editing and physical printers.

## Filled fields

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

| Feature | Built-in generator |
| --- | --- |
| Multiline or comb layout | Unsupported |
| Center or right alignment | Unsupported |
| Dropdown label that differs from the export value | Unsupported |
| Characters outside the field font's encoding | Unsupported |

The Korean sample has an invalid font reference in its default appearance (`Courier 12 Tf`). Poppler reported a font error. In a separate check, giving PDFium a path to Noto CJK made both values visible on screen and after flattening for print. Results depend on the form and available fonts.

## Screen and print differences

* Poppler and PDFium both showed the field marked **NoView** and **Print** only in print.
* On pages with fractional dimensions in points, `pdftocairo -pdf` can shift the content slightly. The shift in `ko.pdf` disappeared when the page size changed from 595.2 × 841.92 to 595 × 842 points.
* The hidden text and checked box in the visibility sample stayed hidden in every tested path.

## Missing or invalid appearances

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

See [how to repeat the checks](dev_test.md#checking-viewers) for the samples, renderer settings and results for the full corpus.
