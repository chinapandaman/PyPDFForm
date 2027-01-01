# Viewer and renderer matrix

A field can hold the right value and still look blank or show different text. Try the filled PDF in the viewer your readers use. If they print it, check the printout too.

## Tested renderers

These checks ran on Linux with PyPDFForm 7.1.0 on December 12, 2026, with all three [appearance settings](basic.md#handling-appearance-streams).

| Renderer | Screen | Print |
| --- | --- | --- |
| Poppler 26.12.0 | Tested | Tested |
| PDFium 159.0.8149.0 | Tested | Tested |
| MuPDF 1.28.2 | Tested | Unverified |
| Apple CoreGraphics | Unverified. An earlier check showed only one line of a multiline field. | Unverified |
| Adobe Acrobat and Reader | Unverified | Unverified |

Browser viewers, interactive editing and physical printers are unverified. A tested renderer can still display a field incorrectly.

## Differences between renderers

* **Password fields:** In a separate check of a password field without an appearance stream, Poppler and PDFium showed asterisks. MuPDF 1.28.2 displayed the password in plain text and included it in extracted text.
* **Registered fonts:** MuPDF substituted a plain font for a [registered font](font.md) unless PyPDFForm generated the field's appearance. The built-in generator [skips some fields](basic.md#built-in-generator), such as centered text.
* **Multiline text:** When MuPDF drew a multiline field itself at automatic font size, it clipped the second line. The built-in generator draws every line.
* **Dropdowns:** When MuPDF drew a dropdown itself, it showed the export value, such as `G`, instead of the label `Grape`. The built-in generator draws the label.
* **Checkboxes:** With `need_appearances=True`, Poppler drew a checked box without its border.
* **Korean text:** In the tested Korean form, Poppler drew neither value, PDFium drew them only when it could find a Korean font, and MuPDF drew both. Results depend on the form and the fonts installed.

Accented text, alignment, comb fields, field colors and untouched fields looked the same in all three.

## Printing

Poppler and PDFium showed a field set to print but not to display only in print. Hidden fields stayed hidden on screen and in print.

## Missing or invalid appearances

Renderers disagree on how to draw a text field or checkbox whose appearance is missing or invalid. After PyPDFForm wrote the PDF, all three showed the text field's value. A checkbox whose value is on could still look unchecked:

* in every tested renderer, when it had no appearance state
* in PDFium, when it had no appearance and its on value wasn't `Yes`

## Image fields

* **Image fields:** In a separate check on macOS on December 25, 2026, Poppler 26.12.0, PDFium 161.0.8216.0 and MuPDF 1.28.2 showed the image of a [filled image field](fill.md#fill-image-field) on screen by default and with `generate_appearance_streams=True`. Poppler and PDFium also showed it in print. Apple CoreGraphics showed it on screen in every mode. Adobe Acrobat 26.003.22210 showed it in every mode. Clicking the field there imported another image, which stayed after saving, and a read-only field didn't react. With `need_appearances=True`, Poppler drew only the field's background and border, and MuPDF drew an empty field. PDFium drew the image itself, almost to the field's edges. Hiding annotations hid the image in Poppler, PDFium and MuPDF. An image drawn with `draw_on_page` showed in Poppler, PDFium, MuPDF and Apple CoreGraphics in every mode, and in Poppler, PDFium and MuPDF also with annotations hidden.

## Digital signatures

* **Digital signatures:** In a separate check on macOS on December 30, 2026, Poppler 26.12.0, PDFium 161.0.8216.0 and MuPDF 1.28.7 showed the signer's name and the signing time of a [signed field](fill.md#sign-with-a-digital-id) on screen, and Poppler and PDFium also in print. A long name got smaller, down to 4 pt, and then was cut off at the field's edge. A name that Helvetica can't show, such as a Chinese one, left `Digitally signed` without a name. Hiding annotations hid the signature, but not an image drawn with `draw_on_page`. MuPDF drew an unsigned signature field as an orange `SIGN` tag. Poppler's `pdfsig` and OpenSSL found every signature valid and covering the whole PDF, and found a changed byte. Adobe Acrobat 26.003.22210 showed the same signer and time in its signature panel, including the long and Chinese names in full. It found no change since signing, and found the changed byte. It called a signature valid when the digital ID was the reader's own, created in Acrobat, and its validity unknown when it didn't trust the signer. Its print preview showed the signature. On January 1, 2027, the same three engines showed both fields of a PDF that [several signers](fill.md#sign-with-a-digital-id) signed in one fill. `pdfsig`, OpenSSL and pyHanko 0.38.3 found each signature valid and covering the PDF up to its own revision, the last one the whole PDF. A changed byte that only the last signature covered failed only that one. Acrobat listed each signer in the order of signing, with its field, and found no change after any signature, also when the later field had a separate widget. It found the changed byte in the last signature only.

The [Developer Guide](dev_test.md#checking-viewers) has the full results and how to repeat the checks.
