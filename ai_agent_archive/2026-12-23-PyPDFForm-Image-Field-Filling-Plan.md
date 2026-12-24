# Keep image fields editable after filling

**December 23, 2026 · Proposal · PyPDFForm 7.3.0 at `61846c49`**

A user should be able to fill an image field, reopen the PDF in Acrobat, click the same field and select a replacement. A second PyPDFForm fill should replace the picture too. Removing the field should leave no picture on the page.

## Work in order

| Step | Deliverable | Depends on |
| --- | --- | --- |
| A · [#2345](https://github.com/chinapandaman/PyPDFForm/issues/2345) | Establish the Acrobat reference and independent checks | Start here |
| B · [#2346](https://github.com/chinapandaman/PyPDFForm/issues/2346) | Build the icon and widget appearance in the destination PDF | A |
| C · [#2347](https://github.com/chinapandaman/PyPDFForm/issues/2347) | Switch image fills to the widget and align the public behavior, tests and benchmark | B |
| D · [#2348](https://github.com/chinapandaman/PyPDFForm/issues/2348) | Exercise repeated widgets, copies and edits after filling | C |
| E · [#2349](https://github.com/chinapandaman/PyPDFForm/issues/2349) | Verify rendering, printing and replacement in viewers | D |

Each step hands its evidence to the next issue. Keep the default change and its affected expectations together in C. Follow the [contribution guide](../docs/dev_changes.md) for a feature branch if the work needs several PRs before it can ship.

## Reproduce the difference

Use the [Acrobat-filled PDF](https://github.com/user-attachments/files/36786910/sample_template_with_image_field.pdf) from the [maintainer's comment on #2345](https://github.com/chinapandaman/PyPDFForm/issues/2345#issuecomment-8017695074) as the shared reference for all five steps. The maintainer opened [the blank template](../pdf_samples/input/sample_template_with_image_field.pdf) in Acrobat, clicked `image_1` on page 1 and imported [the gradient](../image_samples/sample_png_image.png). You can inspect and render the saved result without Acrobat.

The attachment and the blank template have the same filename. Keep the template in `pdf_samples/input/` unchanged. From the repository root, follow the [GitHub access and runner instructions](../AGENTS.md). If you don't already have the reference in `temp/`, download it with the GitHub CLI.

```shell
mkdir -p temp
gh api https://github.com/user-attachments/files/36786910/sample_template_with_image_field.pdf > temp/sample_template_with_image_field.pdf
```

The example verifies the reference checksum and compares all three PDFs in memory. The checksum identifies the uploaded file only. Compare generated output by its structure and rendering.

```python
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pikepdf
from PyPDFForm import PdfWrapper

template = Path("pdf_samples/input/sample_template_with_image_field.pdf")
reference = (Path("temp") / template.name).read_bytes()
assert sha256(reference).hexdigest() == "421086423f5e5a6daa5b8095d724ab34163c354c834794a8b48c0290fc72fc09"
png = Path("image_samples/sample_png_image.png")
source = template.read_bytes()
outputs = {
    "Template": source,
    "Library": PdfWrapper(source).fill({"image_1": png}).read(),
    "Acrobat": reference,
}

for name, data in outputs.items():
    with pikepdf.open(BytesIO(data)) as pdf:
        fields = pdf.Root.AcroForm.Fields
        page = pdf.pages[0]
        print(name, len(fields), len(page.Annots), "image_1" in PdfWrapper(data).widgets)
        for widget in page.Annots:
            if widget.get("/T") == "image_1":
                assert any(field.objgen == widget.objgen for field in fields)
                print(widget.A.JS, list(widget.AP.keys()), widget.MK.get("/IF"))
                if "/I" in widget.MK:
                    print(widget.MK.I.objgen, widget.AP.N.read_bytes())
```

| Observed on this template | Input | Current fill | Acrobat save |
| --- | --- | --- | --- |
| Catalog fields / page 1 annotations | 7 / 4 | 6 / 3 | 7 / 4 |
| `image_1` in reopened `data` | `None` | Key missing | `None` |
| Page 1 XObject resource names | Two existing names | Adds an image | Same two names |
| Widget appearance | Gray placeholder, normal, rollover and down | Widget gone | Normal appearance draws the icon |

The Acrobat save kept all three decoded page content streams identical. Page 1's third annotation is still the same object as the seventh catalog field **within that file**. It keeps `/FT /Btn`, `/Ff 65536`, `/F 4`, `/Rect [170.41 58.97 401.036 212.128]`, `/A/JS (event.target.buttonImportIcon();)`, the gray `/MK/BG`, `/TP 1` and `/IF << /S /A >>`. Neither `/V` nor `/DV` is present.

```text
widget /AP /N   → Form 120  (230.626 × 153.158, paints gray, clips, invokes /FRM)
                      └── /Resources /XObject /FRM ─┐
widget /MK /I   ────────────────────────────────────┴→ Form 121  (1920 × 1080)
                                                           └── /Im0 → Image 122
```

The icon Form scales the unit image by 1920 × 1080. The decoded RGB samples match the PNG. The normal appearance clips first at one point and then at two points, and uses `0.118 0 0 0.1381 2 2 cm` to draw the icon. Acrobat dropped the placeholder `/AP/R` and `/AP/D`. Reopening the Acrobat file with PyPDFForm and calling `read()` kept the shared icon reference in default, need-appearances and generated modes. That check covers the object links only. Object numbers, resource names, exact decimal rounding, compression and file bytes can all vary.

## What the format requires

For this PDF 1.7 template, [ISO 32000-1 §12.7.4.2.2](https://opensource.adobe.com/dc-acrobat-sdk-docs/standards/pdfstandards/pdf/PDF32000_2008.pdf#page=448) rules out `/V` and `/DV` for pushbuttons. [Table 189](https://opensource.adobe.com/dc-acrobat-sdk-docs/standards/pdfstandards/pdf/PDF32000_2008.pdf#page=418) defines the optional normal icon as an indirect Form XObject. [§12.5.5 and Table 168](https://opensource.adobe.com/dc-acrobat-sdk-docs/standards/pdfstandards/pdf/PDF32000_2008.pdf#page=396) describe normal appearance, print use and fallback for omitted rollover and down appearances. [Table 247](https://opensource.adobe.com/dc-acrobat-sdk-docs/standards/pdfstandards/pdf/PDF32000_2008.pdf#page=471) defines icon fitting.

[Acrobat's button import action](https://opensource.adobe.com/dc-acrobat-sdk-docs/library/jsapiref/JS_API_AcroJS.html#buttonimporticon) is how this template implements image selection. The plan targets widgets already identified by `patterns.get_widget_type`. Keep their actions intact without executing scripts. The shared Form, explicit appearance and sample inset are interoperability choices based on this save. Other viewers may display the picture without supporting import.

## A. Establish the reference checks

- Record the reproduction and confirm the proposed behavior below with the maintainer before changing public behavior. [Fill](../docs/fill.md#fill-image-field) explicitly promises removal, so flag the compatibility impact under [versioning](../docs/dev_intro.md#writing-commit-messages). Leave release decisions to maintainers.
- In [test support](../tests/support/checks.py), inspect catalog and page membership, follow actual `Do` operands through local resources, compare the invoked Form with `/MK/I` and inspect decoded pixels, placement and orientation. A reachable but unused image must fail. Compare decoded page contents and existing page images independently.
- Validate the checks against the uploaded Acrobat PDF and negative controls such as the empty template and an overlay. For automated tests, follow [fixture review](../docs/dev_test.md#reviewing-a-fixture-change) before committing the reference under a distinct name in `pdf_samples/input/`, or use a small synthetic equivalent checked against the upload. Tests must run offline from a clean checkout without Acrobat or files in `temp/`.

### Proposed behavior to confirm

* Make retention the default for Python and CLI. Keep paths, binary readers, bytes and CLI options. Keep the existing signature overlay and removal behavior, explicit field removal and raw image drawing. Exclude new flattening options, icon extraction, generic button detection and digital signing.
* Keep the key and its existing widget object, schema and sample data. Treat the supplied image as pending input. After success, `value`, `stream` and the entry in `data` should be `None`, matching the reopened Acrobat file. An omitted key or `None` leaves the existing icon alone. Canceling a pending assignment preserves the committed icon.
* Keep the image default of stretching and the option of centered proportional fit. Apply them inside the usable icon area. Match the two-point inset for this template, preserve the visible background and border and respect full bounds for `/IF/FB true`. Verify different borders before generalizing the inset. Keep fit metadata consistent with the chosen scaling. This revises the benchmark's current full-rectangle assumption.
* Keep the field and set its read-only flag for `readonly=True`. Preserve visibility and print flags. Supply a complete normal appearance in all three [appearance modes](../docs/basic.md#handling-appearance-streams).

## B. Build a widget appearance

Use the existing [image validation and geometry](../PyPDFForm/lib/image.py) and [backend boundaries](../docs/dev_internals.md#backend-adapters). Build a writer-owned icon Form containing the raster and a widget-local normal Form invoking that icon. Keep resource references valid after closing any source. Use local coordinates, account for the widget rectangle and rotation, and avoid adding page resources. Copy shared dictionaries before editing. Retire stale placeholder states as in the reference and protect unrelated custom entries. Refill must replace the old drawing without nesting it beneath the new one.

Check the gradient, portrait JPEG, small icon and transparent PNG, including aspect ratio, orientation, alpha and clipping. Cover [created fields](../PyPDFForm/lib/widgets/image.py) with shared placeholder states and [560.pdf](../pdf_samples/input/scenario/issues/560.pdf), where `ImageSign` lacks `/AP`, uses `/FB true` and chains a `/Hide` action targeting `LoadImage`. Keep this work internal until C.

## C. Change the fill path and its expectations together

1. In [filler.py](../PyPDFForm/lib/filler.py), dispatch `Image` before `Signature` because it subclasses `Signature`. Use the existing writer, occurrence matching and read-only handling. Only actual signatures should reach `_detach_consumed` and the watermark pass. Decode a supplied reader once for repeated occurrences.
2. In [PdfWrapper.fill](../PyPDFForm/lib/wrapper.py), commit pending image input inside the existing rollback boundary. The current `record_pdf_value` skips images, so retaining a source could replay it on an unrelated fill. Test a closed source, another fill, explicit replacement, mixed signatures, queued styles, failed decode or write and successful retry. Preserve live references and local aspect settings across rebuilds.
3. Update affected assertions in `tests/behavior/test_fill.py`, `test_cache.py`, `field_tree/test_parent_cycles.py` and the 2276 case in `tests/scenario/test_issues.py`. Keep signature coverage. Review the 560 scenario and Python and CLI fill examples. Have the maintainer review visual differences and regenerate affected expected PDFs per [testing](../docs/dev_test.md#expected-pdf-environment) in the same change.
4. Update [benchmark.check_image](../scripts/benchmark.py) to require the retained widget, unchanged page images, correct icon pixels, transform and visible Poppler result. Run the old baseline with its own checker and the candidate with its own checker, using identical settings and inputs. The invoking checkout checks even a `--source` run. Compare the two JSON files with `make compare-benchmarks`. Document any [budget tradeoffs](../docs/dev_benchmark.md#break-a-budget-on-purpose), including Form counts.
5. Update the [fill guide](../docs/fill.md), [accessibility caveat](../docs/basic.md#verification-status), [field graph invariant](../docs/dev_internals.md#invariants), [benchmark checks](../docs/dev_benchmark.md#checks) and affected docstrings. Describe how callers can replace a picture and how to use explicit page drawing and removal when they need a static picture.

## D. Verify later edits and document copies

Test multiple widget sizes on one field, separate fields sharing short keys, full names, shared appearances, incompatible types and unrelated annotations. After filling, rename, extract a page, merge two copies, replace just one icon and remove one field. Reopen after each operation. Check the other copy, page ownership, catalog links, actions, valid appearances and absence of residual page drawings. Include an encrypted round trip, generated text in the same form, and a no-op read/write. Use [shared assertions](../docs/dev_test.md#shared-assertions), the [copying rules](../docs/dev_internals.md#copying-between-documents) and corpus and sequence tests. Fix defects exposed within this scope.

## E. Verify interoperability

Compare the uploaded reference, candidate and a second fill with a visibly different image. Record OS, viewer versions, settings, pages and results. Check the gradient corners, margins, border, background and print visibility. Render with annotations enabled and disabled to isolate the widget. Use Poppler and an independent renderer such as MuPDF or PDFium. Follow [viewer guidance](../docs/dev_test.md#checking-viewers) and add a focused image check since the existing sheets alone do not exercise this case.

Have the maintainer or a delegate open the candidate in Acrobat, check hover and press states, replace the image through the button, save, reopen and verify it in PyPDFForm. Check read-only separately. Document unsupported or unverified interactions and any differences. Rendering alone cannot establish editability.

For implementation PRs, start with focused tests, then run `make test-all` (100% coverage) and `make linting`. Follow the [benchmark guide](../docs/dev_benchmark.md#when-to-compare) for affected changes. Keep generated samples and visual review with the maintainer unless delegated.
