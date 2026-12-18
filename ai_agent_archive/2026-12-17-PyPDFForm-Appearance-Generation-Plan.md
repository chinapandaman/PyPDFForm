# Appearance generation for editable PDF forms

**December 17, 2026 · [Tracking issue #2286][issue] · PyPDFForm 7.2.0 at `b5cd97e8`**

**Start with [A](#a-confirm-the-use-case-and-baseline).** The investigation is open. No engine, new dependency, public behavior change or release has been approved. A contributor can take one task and hand the result to the next person using the [report format](#handoff). Read the issue and its latest findings before starting.

The [action plan][group] asks two different questions. **E6-01** asks which fields PyPDFForm should draw itself so users see the intended text. **E6-02** asks whether the best way to do that requires replacing the appearance generator. A small extension could answer yes to the first and no to the second. Keep other PDF operations, the public API and the core rewrite outside this investigation.

| Task | Start when | Return |
| --- | --- | --- |
| A. Confirm the use case and baseline | Now | Reproduction, affected viewers, agreed cases or a reason to stop |
| B. Compare approaches | A identifies an unmet requirement and the maintainer confirms the cases | Reproducible candidate changes and comparison against the current path |
| C. Verify independently | A candidate and its baseline can be run side by side | Results by case, cost and outstanding risks |
| D. Decide | A justifies stopping, or B and C have reported | Separate decisions for E6-01 and E6-02, with supporting evidence |

## A. Confirm the use case and baseline

**Assignment for the next session**

> Take task A of [#2286][issue]. Run the issue example and check the existing viewer cases on the current checkout. Identify a user workflow where the documented appearance settings fall short. Report what was stored, what was drawn and what remains unverified. Recommend the smallest set of cases to require and ask the maintainer to confirm it. Stop before prototyping.

1. Follow [AGENTS.md](../AGENTS.md) and the [Developer Guide](../docs/dev_intro.md). Record `git rev-parse HEAD` and run `make check-zlib` from the repository root. Use `./venv` for standard zlib and the development container for zlib-ng. Record the OS, Python, PDF dependencies including qpdf, renderers and available fonts.
2. Run the [issue example](#issue-example) with [the filled template](../pdf_samples/input/sample_template_filled.pdf). In 7.2.0 both runs retained both lines without writing an `/AP` for `test`. Generated mode redrew the untouched `test_2` on page 2 at 11 pt instead of the original 12 pt, even on a read without edits. Its `/DA` specifies automatic sizing. Check the size in `/AP/N` and compare the rendered field with the input.
3. In the selected environment run `python -m pytest -q tests/behavior/test_appearance_options.py`. Several cases [explicitly expect a missing appearance](../tests/behavior/test_appearance_options.py). A passing test establishes current fallback behavior. It cannot tell whether the viewer drew the intended label or all the lines.
4. Follow [Checking viewers](../docs/dev_test.md#checking-viewers) for the optional dependencies and run `make viewers`. Compare the default, `need_appearances=True` and `generate_appearance_streams=True` sheets for the cases the script builds. Run the additional probes below separately. Each row shows a renderer and output path. Have the maintainer or their delegate review the images. Keep PDFs and images in the ignored run directory and report the observations. Leave expected samples intact.
5. Ask which failing workflow matters to users. Record a report or maintainer-confirmed use case, the input or a shareable reproduction, target viewer and version, screen or print path, font and expected result. Separate failures that a template correction or an available font solves. If the evidence is incomplete, identify the missing check. If no need remains, go to D.

### Issue example

From the repository root, use the Python environment with the development dependencies. Pipe the snippet to `python -` or save it as `temp/example.py` and run `python - < temp/example.py` in a POSIX shell. Both commands put the repository root on the import path for `tests.support`.

```python
from pathlib import Path

from PyPDFForm import PdfWrapper
from tests.support.checks import find_widget, get_normal_appearance

source = Path("pdf_samples/input/sample_template_filled.pdf").read_bytes()
for generate in (False, True):
    form = PdfWrapper(source, generate_appearance_streams=generate)
    form.widgets["test"].multiline = True
    output = form.fill({"test": "First line\nSecond line"}).read()
    print(generate, repr(PdfWrapper(output).data["test"]))
    print("has appearance", "/AP" in find_widget(output, "test"))
    print("untouched stream preserved", get_normal_appearance(source, "test_2")
          == get_normal_appearance(output, "test_2"))
```

### Proposed cases

The [published matrix](../docs/viewers.md) covers 7.1.0. Recheck it on the revision under investigation. Use [the viewer builders](../scripts/viewers.py) so different candidates get the same inputs.

| Case | What to inspect |
| --- | --- |
| `multiline` | Both **First line** and **Second line** fit at automatic size without clipping. Check MuPDF in particular. |
| `dropdown` | The viewer shows **Grape**. The PDF stores `/V (G)` and `/I [1]`. Reopening selects index 1. Select Apple and recheck index 0 and export A. |
| `existing` and `untouched` | Check `test_2` after a read without edits and after filling `test` on page 1. Apply the [preservation checks](#preservation-checks) to the stored drawing in all three modes and to the rendering in default and generated modes. |
| Barcode (separate probe) | Read [1087.pdf](../pdf_samples/input/scenario/issues/1087.pdf) without edits. Check each page's `PDF417BarCode1[0]` independently. All eight share a short name but have different values. Generated mode in 7.2.0 drops all eight appearances. |
| Empty centered fields (separate probe) | Read [PPF-1349.pdf](../pdf_samples/input/scenario/issues/PPF-1349.pdf) without edits. Keep the blank drawings of all 95 centered text widgets whose parent fields have empty values. Generated mode in 7.2.0 drops all 95 drawings even though Poppler 26.12.0 renders page 1 identically at 144 dpi. |
| Blank drawing with a value (separate probe) | In a copy of `sample_template_filled.pdf`, replace the decoded `/AP/N` content of `test_2` with `/Tx BMC EMC` and keep `/V (test2)`. Read without edits twice, once with `/NeedAppearances` absent from the input AcroForm and once with it set to true. For each input, all modes must reopen with `test2`. Generated mode must draw `test2` in the stream and on screen. The other two modes keep the blank stream. |
| Border without text (separate probe) | In a copy of [sample_template_sejda.pdf](../pdf_samples/input/sample_template_sejda.pdf), set `/V (hello)` on the parent field named `date`. Leave the widget's bordered `/AP/N` unchanged. Read without edits with `/NeedAppearances` absent and again with it true. All modes must reopen with `hello`. Generated mode must show `hello` and keep the border. The other two modes keep the original stream. |
| Stale drawing (separate probe) | In a copy of `sample_template_filled.pdf`, set only `/V` on `test_2` to `updated`, leaving `/AP/N` drawing `test2`. Fill `test` with `new`. All modes must reopen with `updated`. Generated mode must draw `updated`. The other two modes keep the original stream. |
| `winansi`, `font`, `center`, `right`, `comb`, `created` | Check accents, registered font, alignment, one letter per cell, border and background. Also combine the registered font with centering and try a resize. These combinations need separate probes. |
| `korean` and [#1153](https://github.com/chinapandaman/PyPDFForm/issues/1153) | The Korean sample has an invalid font reference. Compare a valid font setup. The Thai report concerns 3.4.0. Use current APIs and a font with the needed glyphs, and check registration, glyph positioning and viewer substitution separately. Report missing fonts or an unavailable reference rendering. |
| `visibility` and malformed inputs | Check screen versus print visibility and checkbox states. Compare against the current baseline, including known limitations. |

Start with multiline text and the dropdown because the earlier viewer checks found incorrect visible content. Demand for a particular script, shaping or fallback needs its own evidence. Record which cases are required, which guard against regressions and which are exploratory.

### Preservation checks

Preserve an existing, structurally valid untouched drawing unless a mismatch is confirmed. Use `assert_valid_appearances` to check structure and record malformed inputs separately. Preserve the drawing if the comparison is uncertain or the field has a format action. For example, the `AFNumber_Format` fields in [sample_template_with_full_key.pdf](../pdf_samples/input/sample_template_with_full_key.pdf) can display a number differently from `/V`. For a dropdown, use the selected label as the display text.

For a field with known display text and no format action, treat either of these cases as a confirmed mismatch.

- The readable field text clearly disagrees with the expected display text, as when `test2` is still drawn after the value changes to `updated`.
- The display text is nonempty but the drawing shows only field decoration or paints nothing. Both the bordered `date` drawing and the empty `/Tx BMC EMC` section above lack the expected text. Keep blank drawings for empty values.

Distinguish decoration from content that could represent the value.

1. When the drawing marks variable text with `/Tx BMC … EMC`, inspect the marked section for value content. The background and underline outside it in [soda.pdf](../pdf_samples/input/scenario/tools/soda.pdf) are decoration.
2. Without a marked section, inspect the whole drawing. In these samples, look for border or background rectangles spanning at least 80% of both dimensions of the appearance box (`/BBox`), underlines spanning at least 80% of its width and comb dividers spanning at least 80% of its height. Check the position and field type too. The regularly spaced lines in [PPF-939.pdf](../pdf_samples/input/scenario/issues/PPF-939.pdf) divide comb cells. Length alone cannot distinguish a divider from a barcode stroke.
3. Check for text, XObjects (`Do`), inline images, shading and other painted paths. Keep images and barcodes, including narrow bars drawn with paths. If a mark could represent the value and its role is unclear, preserve the drawing. When repairing a confirmed mismatch, keep the field decoration.

In generated mode, score confirmed mismatches against the expected display text. Exclude these repairs from the checks for an unchanged drawing and rendering below. In the blank drawing probe, Poppler 26.12.0 showed `test2` in the input only when `/NeedAppearances` was true. Generated mode cleared the flag and drew `test2` for both inputs. Restoring the blank stream would hide the value.

For `untouched`, use page 2 of [sample_template_filled.pdf](../pdf_samples/input/sample_template_filled.pdf) (`FILLED` in `scripts/viewers.py`) with the value `test2`. For the barcode on page 1 of `1087.pdf`, `/V` is `I-140|06/07/24|1` and `/AP/N` draws the image with `/PmdIm0 Do`. Apply these checks to each drawing marked for preservation.

**Stored drawings in all modes.** Compare the final output after generation and filtering with the original input. Require the original value, unchanged decoded `/AP/N` content and equivalent resources. For state dictionaries, check each drawing and the selected `/AS`. Follow references and compare decoded resource data and drawing properties. Object numbers and compression can change. A missing drawing fails even when the rendered pixels match.

**Visual comparisons.** Use the same viewer, fonts and resolution. Run candidates on the original input and render their output as written. A visible change from the applicable reference fails preservation in default and generated modes. For example, the smaller text in the generated `untouched` crop fails this check.

| Mode | Visual reference for drawings to preserve |
| --- | --- |
| Default | Render the original input with its flag unchanged. |
| `generate_appearance_streams=True` | If the input sets `/NeedAppearances` to true, render a separate copy with only that flag cleared. Record the original viewer redraw separately. Otherwise render the original input. |
| `need_appearances=True` alone | Score the stored drawings and resources. Record viewer redraws separately without counting them as preservation failures. |

In the blank drawing probe with `/NeedAppearances` true, also check the untouched `check_2` on page 2. Poppler 26.12.0 at 144 dpi omitted its border in the original input and default output. Generated output matched the reference with the flag cleared. Both checkbox drawings and `/AS /Yes` stayed unchanged. In the bordered `date` probe, compare page 1 outside the repaired field with the same mode-specific reference.

## B. Compare approaches

Use the case list from A. Keep experiments isolated from the production branch and dependency declarations. Supply a reproducible patch or revision, instructions and the smallest failing example for each approach. An approach ruled out before implementation needs a concrete reason.

Apply **E6-01** to all three approaches. Approach 1 keeps qpdf responsible for drawing and serves as the focused repair. Approaches 2 and 3 replace qpdf for the fields they draw, even when they use only existing dependencies. Both must also pass **E6-02** in [D](#d-decide), including a material advantage over the best focused repair and a rollback path.

1. **Extend the current generator.** Trace [field updates](../PyPDFForm/lib/patterns.py), [output staging](../PyPDFForm/lib/wrapper.py), [appearance filtering](../PyPDFForm/lib/egress.py) and [qpdf generation](../PyPDFForm/lib/pikepdf_adapter.py). Try the smallest repair for the required case. Check what qpdf replaces and what the filter removes. Keeping a drawing that shows the wrong export or a question mark fails the case.
2. **Draw individual widget appearances with existing dependencies.** Try constructing a normal appearance stream using the existing drawing and font adapters. Explain how to identify changed occurrences, including shared fields, property-only edits and newly created widgets. Check whether the output stage has that information. Preserve valid untouched appearances. A page overlay or flattened form cannot demonstrate editable output.
3. **Consider a specialized engine for a remaining gap.** Name the failing case first. Compare supported scripts, packaging on supported platforms, installed size, licensing, font redistribution, maintenance and fallback behavior. Prototype a viable candidate against the same cases before recommending adoption.

Apply the [preservation checks](#preservation-checks) to every candidate. Account for both qpdf redrawing a widget and [`_remove_unsupported_appearances`](../PyPDFForm/lib/egress.py) deleting its drawing. Prevent both changes for protected drawings or restore the original streams and resources after filtering. In generated mode, regenerate confirmed stale drawings using the current display text. Explain how the candidate distinguishes a confirmed mismatch from an uncertain one.

Keep the [backend and transaction boundaries](../docs/dev_internals.md) intact. Document any additional inputs needed by generation and how they affect cache reuse, rollback and retry. Explain how an unsupported field falls back and how to return to the current generator.

## C. Verify independently

Reproduce the candidate from B without relying on its author's screenshots. For each required case record baseline and candidate results side by side.

- **Stored and editable.** Inspect the field tree and each widget independently with a PDF reader. Check values, options, flags, `/AP/N`, bounding boxes and referenced fonts. Use the [shared checks](../docs/dev_test.md#shared-assertions), reopen, change the value and save again. Check interactive edits separately in a target viewer before claiming viewer editability.
- **Visible.** Compare Poppler, PDFium and MuPDF screen output, plus the applicable Poppler and PDFium print paths. Include the affected viewer even when it falls outside the harness. Inspect the drawing itself so viewer regeneration cannot mask a missing or incorrect stream. Record skipped checks as unverified. Printing to PDF does not test a physical printer.
- **Preserved.** Check both other appearance settings, unrelated annotations and untouched widgets, repeated reads, shared widgets and failed generation followed by retry. The corpus comparison in `make viewers` uses default reads. Exercise generated mode separately on relevant corpus samples.
- **Cost.** On the same machine measure identical fills with generation enabled, including first and repeated reads, elapsed time, peak memory, output bytes and font and object counts. Report run counts, variation, dependency differences and resource limits. Follow the [workload guidance](../AGENTS.md#resource-intensive-workloads). The [standard benchmarks](../docs/dev_benchmark.md#compare-two-versions) check broader regressions with default settings. They do not measure generation directly. Compare matched environments with `make benchmark` and `make compare-benchmarks`. Report incompatible environments separately.

## D. Decide

| Decision | Proceed only when | Otherwise |
| --- | --- | --- |
| E6-01 · Broader generation | A confirmed workflow improves across the agreed renderers, required cases pass and fields remain correct and editable | Keep the documented policy. Record the unmet case or missing evidence and what could change the decision. |
| E6-02 · Replace the generator | A candidate meets the same requirements and demonstrates a material advantage over the best focused repair, with acceptable costs and a rollback path | Retain the existing backend. State whether a smaller change is worthwhile. |

Record the maintainer's decisions separately from recommendations. If proceeding, propose the smallest independently reviewable change, its acceptance tests and remaining exclusions. Follow the [pull request requirements](../docs/dev_changes.md) for subsequent implementation. Leave issue closure, defaults, dependency adoption and release timing to the maintainer.

## Handoff

Return this report to the maintainer or add it to [#2286][issue] when authorized. Include enough detail to reproduce the result without access to the original machine.

- **Task and revision** including the baseline, candidate and environment.
- **Reproduction** including commands, input paths, fonts, appearance settings and any local changes.
- **Results** with one row per case, mode and viewer. Include the stored value, appearance, visible result, edit outcome and cost where measured.
- **Limitations** including missing evidence, failed attempts and skipped checks with reasons.
- **Recommendation** including the next task, any blocking decision and who confirmed the scope.

[issue]: https://github.com/chinapandaman/PyPDFForm/issues/2286
[group]: 2026-10-10-PyPDFForm-Action-Plan-by-Effort-Level.md#group-6--conditional-redesign-or-rewrite
