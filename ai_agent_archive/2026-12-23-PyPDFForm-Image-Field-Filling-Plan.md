# Fill image fields by default and offer page drawing per field

**December 23, 2026 · Revised December 24 after [#2350](https://github.com/chinapandaman/PyPDFForm/pull/2350) · Completed December 25, 2026**

All [five steps](#work-in-order) are complete. Python and the CLI now keep image fields editable by default. [PR #2365](https://github.com/chinapandaman/PyPDFForm/pull/2365) introduced this breaking change for v8.0.0, as the maintainer [decided in step A](https://github.com/chinapandaman/PyPDFForm/issues/2345#issuecomment-8045770863). Enable `draw_on_page` to draw the image on the page and remove the field.

[PR #2367](https://github.com/chinapandaman/PyPDFForm/pull/2367) completed the [viewer checks](../docs/dev_test.md#image-fields). The maintainer visually compared the five regenerated PDFs from [step C](https://github.com/chinapandaman/PyPDFForm/issues/2347) with their v7.3.0 versions and found no issues. All 13 acceptance criteria for that step are met.

The rest of this document is the original proposal, kept for reference.

Give each [image widget](../PyPDFForm/lib/middleware/image.py) a boolean `draw_on_page` setting. A caller should be able to fill a photo and a logo together, then reopen the PDF in Acrobat and click the photo to replace it. The logo can stay on the page even when the viewer hides form fields.

| `draw_on_page` | What happens when an image is supplied | After reopening |
| --- | --- | --- |
| `False` (new default) | Set the button icon and normal appearance. Leave page content alone. | The field remains. Fill again to replace the picture, or remove the field to remove the picture. |
| `True` (current behavior) | Draw on the page and remove the matching image widgets. | The picture remains as page content. There is no image button to click or refill. |

Choose drawing when the picture must remain visible with annotations hidden or a viewer regenerates the button incorrectly with `need_appearances=True`. Neither appearance settings nor `readonly=True` switch paths. Keep the caller's appearance settings for the rest of the form.

## Proposed usage

Set the option before filling to keep today's behavior for `image_1`. Omit the assignment to keep the button. These examples target step C.

```python
from PyPDFForm import PdfWrapper

pdf = PdfWrapper("pdf_samples/input/sample_template_with_image_field.pdf")
pdf.widgets["image_1"].draw_on_page = True
pdf.fill({"image_1": "image_samples/sample_png_image.png"})
```

The same choice belongs beside `path` in a CLI fill data file. A plain path uses the new default.

```yaml
image_1:
  path: image_samples/sample_png_image.png
  draw_on_page: true
```

## Work in order

| Step | Deliverable | Depends on |
| --- | --- | --- |
| A · [#2345](https://github.com/chinapandaman/PyPDFForm/issues/2345) | Establish separate checks for the Acrobat button and current drawing | Start here |
| B · [#2346](https://github.com/chinapandaman/PyPDFForm/issues/2346) | Build the icon and widget appearance in the destination PDF | A |
| C · [#2347](https://github.com/chinapandaman/PyPDFForm/issues/2347) | Add the per-field choice, change the default and update tests, docs and benchmark | B |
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

The example checks the reference checksum and reproduces the original comparison at PyPDFForm 7.3.0 (`61846c49`). After C, uncomment the assignment so the `Library` output matches the **Current fill** column again. The checksum identifies the uploaded file only. Compare generated output by its structure and rendering.

```python
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pikepdf
from PyPDFForm import PdfWrapper

template = Path("pdf_samples/input/sample_template_with_image_field.pdf")
reference = (Path("temp") / template.name).read_bytes()
assert (
    sha256(reference).hexdigest()
    == "421086423f5e5a6daa5b8095d724ab34163c354c834794a8b48c0290fc72fc09"
)
png = Path("image_samples/sample_png_image.png")
source = template.read_bytes()
library = PdfWrapper(source)
# library.widgets["image_1"].draw_on_page = True
outputs = {
    "Template": source,
    "Library": library.fill({"image_1": png}).read(),
    "Acrobat": reference,
}

for name, data in outputs.items():
    with pikepdf.open(BytesIO(data)) as pdf:
        fields = pdf.Root.AcroForm.Fields
        page = pdf.pages[0]
        print(
            name,
            len(fields),
            len(page.Annots),
            PdfWrapper(data).data.get("image_1", "missing"),
            sorted(page.Resources.XObject.keys()),
        )
        for widget in page.Annots:
            if widget.get("/T") == "image_1":
                assert any(field.objgen == widget.objgen for field in fields)
                print(widget.A.JS, list(widget.AP.keys()), widget.MK.get("/IF"))
                if "/I" in widget.MK:
                    normal = widget.AP.N
                    print(normal.read_bytes())
                    for operands, operator in pikepdf.parse_content_stream(normal):
                        if str(operator) == "Do":
                            invoked = normal.Resources.XObject[str(operands[0])]
                            print("Icon", widget.MK.I.objgen, "invoked", invoked.objgen)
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

The icon Form scales the unit image by 1920 × 1080. The normal appearance clips first at one point and then at two points, and uses `0.118 0 0 0.1381 2 2 cm` to draw the icon. Acrobat dropped the placeholder `/AP/R` and `/AP/D`. Object numbers, resource names, exact decimal rounding, compression and file bytes can all vary.

**Transparency.** The gradient is RGBA. Its alpha is 255 on the top row, 127 at row 540 and 0 on the bottom row. Acrobat kept the RGB samples but wrote an opaque `/DeviceRGB` image without a soft mask. The current PyPDFForm page image has an `/SMask` matching the PNG's alpha channel. Use the Acrobat file for the button structure and the original PNG for transparency.

**Screen rendering.** Opening the Acrobat save with PyPDFForm and calling `read()` kept the shared icon link in all three modes. Rendering page 1 with the [viewer helpers](../scripts/viewers.py) at 72 dpi gave these results on macOS.

| Mode | Poppler 26.12.0 | MuPDF 1.28.2 | PDFium 161.0.8216.0 |
| --- | --- | --- | --- |
| Default | Picture | Picture | Picture |
| `need_appearances=True` | Gray box | Blank | Picture |
| `generate_appearance_streams=True` | Picture | Picture | Picture |

These observations apply to the reference after serialization. A valid `/AP/N` alone cannot guarantee visibility when a viewer regenerates appearances.

**Drawing baseline.** At `ede110da`, filling the blank template with the gradient still produced six fields and three page 1 annotations with `need_appearances=True`. The flag stayed set. At 72 dpi the picture was visible in all three renderers. Within each renderer the crop inside the field rectangle was identical across the three modes. Poppler's `-hide-annotations` also left that crop unchanged. These are screen checks of the existing path. Step E checks both implementations and print output.

## What the format requires

For this PDF 1.7 template, [ISO 32000-1 §12.7.4.2.2](https://opensource.adobe.com/dc-acrobat-sdk-docs/standards/pdfstandards/pdf/PDF32000_2008.pdf#page=448) rules out `/V` and `/DV` for pushbuttons. [Table 189](https://opensource.adobe.com/dc-acrobat-sdk-docs/standards/pdfstandards/pdf/PDF32000_2008.pdf#page=418) defines the optional normal icon as an indirect Form XObject. [§12.5.5 and Table 168](https://opensource.adobe.com/dc-acrobat-sdk-docs/standards/pdfstandards/pdf/PDF32000_2008.pdf#page=396) describe normal appearance, print use and fallback for omitted rollover and down appearances. [Table 247](https://opensource.adobe.com/dc-acrobat-sdk-docs/standards/pdfstandards/pdf/PDF32000_2008.pdf#page=471) defines icon fitting.

[Acrobat's button import action](https://opensource.adobe.com/dc-acrobat-sdk-docs/library/jsapiref/JS_API_AcroJS.html#buttonimporticon) is how this template implements image selection. The plan targets widgets already identified by `patterns.get_widget_type`. Keep their actions intact without executing scripts. The shared Form, explicit appearance and sample inset are interoperability choices based on this save. Other viewers may display the picture without supporting import.

## A. Establish the reference checks

- Record both baselines and confirm the sizing, transparency and viewer expectations below. Keeping drawing available still changes [documented behavior](../docs/fill.md#fill-image-field) for callers who omit the flag. Ask the maintainer [which version should ship the new default](../docs/dev_intro.md#issue-triage). If it requires a major release, mark C's commit and PR title with [`!`](../docs/dev_intro.md#writing-commit-messages).
- In [test support](../tests/support/checks.py), inspect catalog and page membership, follow actual `Do` operands through local resources, compare the invoked Form with `/MK/I` and inspect placement and orientation. A reachable but unused image must fail. Check decoded RGB samples against the PNG and the soft mask separately against its alpha channel. Expect the Acrobat reference to lack the mask. Compare decoded page contents and existing page images independently.
- Check the current drawing separately. Expect the button to be gone, the page to draw the supplied pixels at the field bounds and unrelated images to remain. The current drawing must fail the button check and the Acrobat save must fail the drawing check. A blank template should pass neither. For automated tests, follow [fixture review](../docs/dev_test.md#reviewing-a-fixture-change) before committing the reference under a distinct name in `pdf_samples/input/`, or use a small synthetic equivalent checked against the upload. Tests must run offline from a clean checkout without Acrobat or files in `temp/`.

### Behavior to test

* Apply the choice to every matching image occurrence of the field key. Keep Python paths, binary readers and bytes. Signatures always draw and detach. Leave explicit field removal, raw drawing and button detection unchanged. Exclude icon extraction and digital signing.
* For a retained button, keep the key and its existing widget object, schema and sample data. Treat the supplied image as pending input. After success, `value`, `stream` and the entry in `data` should be `None`, matching the reopened Acrobat file. Without pending input, an omitted key or `None` leaves the field alone in both modes. Setting the flag alone never draws or removes anything. Canceling a pending assignment preserves the committed icon.
* Both paths stretch by default and center a proportional fit with `preserve_aspect_ratio=True`. Drawing uses the full field rectangle as today. Fit a retained button's picture inside its icon area. Match the two-point inset for this template, preserve the visible background and border and respect full bounds for `/IF/FB true`. Verify different borders before generalizing the inset. Keep fit metadata consistent with the chosen scaling. In step C, `image_and_text` checks placement inside the icon area. `draw_image_and_text` keeps the full-rectangle check.
* Preserve the supplied alpha as a soft mask, as current fills do. For a retained button the gray background should show through transparent pixels. For drawing the underlying page should show through. Acrobat's opaque rendering will differ.
* Set the read-only flag on surviving fields for `readonly=True`. For retained buttons, keep the import action. Preserve visibility and print flags. Supply a complete normal appearance in all three [appearance modes](../docs/basic.md#handling-appearance-streams). Require visibility in default and generated modes. Accept viewer-dependent visibility with `need_appearances=True` and keep the caller's setting.

## B. Build a widget appearance

Use the existing [image validation and geometry](../PyPDFForm/lib/image.py) and [backend boundaries](../docs/dev_internals.md#backend-adapters). Build a writer-owned icon Form containing the raster and a widget-local normal Form invoking that icon. Keep resource references valid after closing any source. Use local coordinates, account for the widget rectangle and rotation, and avoid adding page resources. Copy shared dictionaries before editing. Retire stale placeholder states as in the reference and protect unrelated custom entries. Refill must replace the old drawing without nesting it beneath the new one.

Check the RGBA gradient, [a second transparent PNG](../image_samples/sample_transparent_png.png), portrait JPEG and small icon, including aspect ratio, orientation, alpha and clipping. Cover [created fields](../PyPDFForm/lib/widgets/image.py) with shared placeholder states and [560.pdf](../pdf_samples/input/scenario/issues/560.pdf), where `ImageSign` lacks `/AP`, uses `/FB true` and chains a `/Hide` action targeting `LoadImage`. Keep this builder internal until C. The drawing path continues to use the existing page placement code.

## C. Change the fill path and its expectations together

1. Declare `draw_on_page: bool = False` on `Image`. Extend the inherited `LOCAL_SETTINGS` and `SETTING_RULES` with the new name and its `Boolean()` rule. Register it in `TYPE_SPECIFIC_PROPERTIES` so the [widget checks](../PyPDFForm/lib/middleware/base.py) reject it on other widget types. Keep both settings across renames and rebuilds on the wrapper. Neither setting is stored in the PDF. Reopening the bytes restores the defaults. When copying a form, `draw_on_page` follows `preserve_aspect_ratio` as described in D.
2. Extend the [CLI fill schema and normalization](../PyPDFForm/cli/root.py) for nested image input only. Allow `draw_on_page` alongside `path` and `preserve_aspect_ratio`. Test omission, both booleans, invalid values and rejection on signatures. Keep the flat Python value schema and existing CLI path shorthand.
3. In [filler.py](../PyPDFForm/lib/filler.py), handle `Image` with `draw_on_page=False` before the `Signature` branch because `Image` subclasses it. Use B for each matching occurrence in the working writer. Return `False` from `update_widget` for retained buttons. Only images selected for drawing and actual signatures enter `signature_image_handler`, `_detach_consumed` and the watermark pass. Read a supplied stream once per key for repeated occurrences.
4. In [PdfWrapper.fill](../PyPDFForm/lib/wrapper.py), clear consumed input on retained buttons within the rollback boundary. `record_pdf_value` skips images. Test a closed source followed by an unrelated fill, explicit replacement, queued styles and a mixed fill with both image choices and a signature. Check widget identity and local settings through the rebuild triggered by drawing. Failed decoding or serialization must leave the previous PDF, references, settings and pending edits ready for retry.
5. Keep the existing removal and page drawing assertions under explicit `True` in `tests/behavior/test_fill.py`, `test_cache.py`, `field_tree/test_parent_cycles.py` and the 2276 case in `tests/scenario/test_issues.py` where applicable. Add default retention checks and keep signature coverage. Review the 560 scenario and Python and CLI fill examples. Have the maintainer review visual differences and regenerate affected expected PDFs per [testing](../docs/dev_test.md#expected-pdf-environment) in the same change.
6. Exercise both paths in all three appearance modes. Keep `image_and_text` on the default path. Update [benchmark.check_image](../scripts/benchmark.py) to require the retained widget, unchanged page drawings, correct icon pixels and transform, and a visible default-mode Poppler result inside the usable area. Add `draw_image_and_text` with the same inputs and `draw_on_page=True`. Keep today's `check_image` logic for that task, including removal, full-rectangle placement, pixels and Poppler visibility. The drawing task measures detachment, watermark merging and the widget rebuild that signatures also use. Require `pdftoppm` whenever either task is selected. Add `draw_image_and_text` to `SHORT_TIME_BUDGETS` at `0.15` to keep the current time allowance for drawing.
7. Show the migration examples above, replacement, transparency and the `need_appearances=True` limitation in the [fill guide](../docs/fill.md). Explain when to opt into page drawing in the [viewer matrix](../docs/viewers.md). Update the [accessibility caveat](../docs/basic.md#verification-status), [field graph invariant](../docs/dev_internals.md#invariants) and affected docstrings. Describe both benchmark [tasks](../docs/dev_benchmark.md#tasks) and their [checks](../docs/dev_benchmark.md#checks). Add a +15% time row for `draw_image_and_text` to [Budgets](../docs/dev_benchmark.md#budgets). Note that the [baseline](../docs/dev_benchmark.md#baseline) predates this task and leave its measurements unchanged.

### Compare the two fill paths

The invoking checkout checks even a `--source` run. C's checker would reject the missing widget in master's output. Run each checkout's own checker with the same dependencies and settings. `make compare-benchmarks` requires identical task names. Select the eight shared tasks on both sides and measure the new drawing task separately. From the candidate root with standard zlib, use a fresh worktree and share the existing virtual environment.

```shell
git worktree add --detach ../PyPDFForm-before master
ln -s "$PWD/venv" ../PyPDFForm-before/venv
make -C ../PyPDFForm-before check-zlib
shared="--task style_fill_write --task image_and_text"
shared="$shared --task extract_10 --task extract_50 --task extract_100"
shared="$shared --task merge_10 --task merge_100 --task worker"
make -C ../PyPDFForm-before benchmark ARGS="$shared --output temp/master.json"
make benchmark ARGS="$shared --output temp/candidate.json"
make benchmark ARGS="--task draw_image_and_text --output temp/drawing.json"
make compare-benchmarks BEFORE=../PyPDFForm-before/temp/master.json AFTER=temp/candidate.json
```

For C, compare `draw_image_and_text` by hand with master's `image_and_text`, which draws the same image. Apply the same limits to cold and warm runs separately. Median time may increase by up to 15% and median peak memory by up to 5%. Compare the highest output sizes and counts across runs. Output size may increase by up to 1%. No count may increase.

Report the manual results alongside the shared comparison. For either comparison, follow [Break a budget on purpose](../docs/dev_benchmark.md#break-a-budget-on-purpose) for any accepted increase beyond a limit, including extra Form XObjects. Once both revisions include the drawing task, run the full suite on each.

Save the comparison and any results you need before cleanup. Remove the link with `unlink ../PyPDFForm-before/venv`, then run `git worktree remove ../PyPDFForm-before`.

## D. Verify later edits and document copies

Before filling, set both `draw_on_page` and `preserve_aspect_ratio` to `True` on `image_1`. Make each copy independently, check both settings and fill the copy without reassigning them. Verify the result after reopening and confirm the original keeps its settings and unfilled button.

| Operation | Settings on the copy | Expected fill |
| --- | --- | --- |
| `PdfArray([pdf]).merge().pdf` | Both `True`. The merge copies the widgets. | Draw proportionally and remove the button. |
| `PdfArray([pdf, PdfWrapper(template)]).merge().pdf` | Both `False` on `image_1` and `image_1-1`. The merge rebuilds widgets from PDF data. | Fill both keys. Keep both buttons and stretch each icon. |
| `pdf.pages[0]` or `PdfWrapper(pdf.read())` | Both `False`. Each wrapper reads the PDF data. | Keep the button and stretch the icon. |

For retained buttons, test multiple widget sizes on one field, separate fields sharing short keys, full names, shared appearances, incompatible types and unrelated annotations. After filling, rename, extract a page, merge two copies, replace just one icon and remove one field. Reopen after each operation. Check the other copy, page ownership, catalog links, actions, valid appearances and absence of residual page drawings. Include an encrypted round trip, generated text in the same form, and a no-op read/write. Use [shared assertions](../docs/dev_test.md#shared-assertions), the [copying rules](../docs/dev_internals.md#copying-between-documents) and corpus and sequence tests. Fix defects exposed within this scope.

Repeat extraction and merging with a drawn image. Each copy should keep the page drawing without recreating a field. In a separate test, set `draw_on_page=True` on just one copy of a retained button and supply a different image. Only that copy loses the button. Check that its page shows the new picture exactly once and that the other copy still has its original icon and action.

## E. Verify interoperability

For retained buttons, compare the uploaded reference, candidate and a second fill with a visibly different image. Check placement, margins and border against the reference. For the proposed alpha handling, compare the candidate with the PNG composited over the gray background. Expect blue and red near the top and a fade toward gray at both bottom corners. Use the decoded RGB samples to check orientation independently of the mask.

Use Poppler and an independent renderer such as MuPDF or PDFium. Check visibility in default and generated modes. With `need_appearances=True`, record each viewer's result against the table above. Report screen and print separately, including OS, versions, settings and pages. Render with annotations enabled and disabled to isolate the widget. Follow [viewer guidance](../docs/dev_test.md#checking-viewers) and add a focused image check since the existing sheets alone do not exercise this case.

Generate a separate drawing from the blank template in each mode. Compare with the drawing baseline above, including full bounds, transparency over the page and visibility with annotations hidden. Verify that the button is gone. Check screen and print independently, especially with `need_appearances=True`.

Have the maintainer or a delegate open the retained button in Acrobat, check hover and press states, replace the image through the button, save, reopen and verify it in PyPDFForm. Check read-only separately. Document unsupported or unverified interactions and any differences. Rendering alone cannot establish editability.

For implementation PRs, start with focused tests, then run `make test-all` (100% coverage) and `make linting`. Follow the [benchmark guide](../docs/dev_benchmark.md#when-to-compare) for affected changes. Keep generated samples and visual review with the maintainer unless delegated.
