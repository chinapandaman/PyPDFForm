# Appearance generation for editable PDF forms

**December 17, 2026 · [Tracking issue #2286][issue] · PyPDFForm 7.2.0 at `b5cd97e8`**

**Outcome, December 19, 2026:** the investigation is complete.

- **Decisions:** on December 17, the maintainer decided to proceed with E6-01 for multiline text at automatic size and for dropdown labels. Under E6-02, qpdf is replaced only for multiline, non-comb text fields, with no engine or new dependency.
- **Implementation:** [PR #2288](https://github.com/chinapandaman/PyPDFForm/pull/2288), [PR #2289](https://github.com/chinapandaman/PyPDFForm/pull/2289) and [PR #2290](https://github.com/chinapandaman/PyPDFForm/pull/2290) implemented the decisions.
- **Independent verification.** In `mupdf-gl` 1.28.7 on macOS, the maintainer confirmed that the dropdown showed `Grape` and both lines of text fit, then edited both fields. E6-01 and E6-02 are complete for these cases.
- **After a MuPDF save.** The dropdown shows `Apple` but its stored index still points to `Grape`. The text field stores both edited lines, but MuPDF and Poppler show only `Third` when rendering the saved page. The [action plan][outcome] records the checks and limitations. The [Task D handoff](https://github.com/chinapandaman/PyPDFForm/issues/2286#issuecomment-7831428388) explains the original decisions.

The tasks below record how the investigation was run.

The [action plan][group] asks which additional fields PyPDFForm should draw itself (E6-01) and whether doing so requires replacing the appearance generator (E6-02). A focused repair could expand support while keeping qpdf. Other PDF operations, an API redesign and a core rewrite are outside this investigation.

Start with [Task A](#a-confirm-the-use-case-and-baseline) or resume from the latest findings in [#2286][issue]. Use the [handoff format](#handoff) after each task. No engine, new dependency, public behavior change or release has been approved.

| Task | Start when | Return |
| --- | --- | --- |
| [A. Confirm the use case and baseline](#a-confirm-the-use-case-and-baseline) | Now | Reproduction, affected viewers, agreed cases or a reason to stop |
| [B. Compare approaches](#b-compare-approaches) | A identifies an unmet requirement and the maintainer confirms the cases | Reproducible candidates and a comparison with the current generator |
| [C. Verify independently](#c-verify-independently) | A candidate and its baseline can be run side by side | Results by case, costs and outstanding risks |
| [D. Decide](#d-decide) | A justifies stopping, or B and C have reported | Separate decisions for E6-01 and E6-02 with supporting evidence |

## A. Confirm the use case and baseline

Start with multiline text and dropdown labels. Identify a user workflow where the [documented settings](../docs/basic.md#handling-appearance-streams) fall short. **Stop before prototyping.**

1. Follow [AGENTS.md](../AGENTS.md) and the [Developer Guide](../docs/dev_intro.md). Record `git rev-parse HEAD` and run `make check-zlib` from the repository root. Use `./venv` for standard zlib and the development container for zlib-ng.
2. Run the [issue example](#issue-example) and `python -m pytest -q tests/behavior/test_appearance_options.py`. Several [tests](../tests/behavior/test_appearance_options.py) expect missing appearances when the viewer must draw the field. Verify the visible result separately.
3. Review the [viewer sheets](#viewer-sheets) and run the [manual probes](#manual-probes). Compare the current revision with the [earlier observations](#earlier-observations). Report what was stored, what appeared and what remains unverified.
4. Record a user report or maintainer-confirmed use case with a shareable input or reproduction, target viewer and version, screen or print path, font and expected result. Identify cases a template correction or an available font resolves. Require separate evidence for each script, shaping or fallback need.
5. Recommend the smallest required set of cases and ask the maintainer to confirm it. Mark the other cases as regression checks or exploratory work. Identify missing evidence. If no need remains, go to [D](#d-decide).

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
    print(
        "untouched stream preserved",
        get_normal_appearance(source, "test_2")
        == get_normal_appearance(output, "test_2"),
    )
```

### Viewer sheets

Follow [Checking viewers](../docs/dev_test.md#checking-viewers) for the optional dependencies and run `make viewers`. The [script](../scripts/viewers.py) builds sheets for default mode, `need_appearances=True` alone and `generate_appearance_streams=True` (generated mode). Each row shows a renderer and output path. Have the maintainer or their delegate review the images. Keep the outputs in the ignored run directory and leave expected samples intact.

| Sheet | What to check |
| --- | --- |
| `multiline` | Both **First line** and **Second line** fit at automatic size without clipping. Check MuPDF in particular. |
| `dropdown` | The viewer shows **Grape**. The PDF stores `/V (G)` and `/I [1]`. Reopening selects index 1. |
| `existing`, `untouched` | Fill `test` on page 1 of [sample_template_filled.pdf](../pdf_samples/input/sample_template_filled.pdf) with `new`. Check the drawing, size in `/AP/N` and value `test2` of `test_2` on page 2 using the [preservation checks](#preservation-checks). |
| `winansi`, `font`, `center`, `right`, `comb`, `created` | Check accents, registered font, alignment, one letter per cell, border and background. |
| `korean` | Check both Korean values and record the fonts available to the renderer. |
| `visibility` and malformed inputs | Compare screen and print visibility and checkbox states with the baseline. |

### Manual probes

Run these checks separately in all three modes. Work on copies of the inputs. The [preservation checks](#preservation-checks) apply to every candidate.

| Probe | Setup and expected result |
| --- | --- |
| Untouched fields | Read `sample_template_filled.pdf` without edits. Repeat the page 2 checks from `untouched`. |
| Dropdown and styling | Select Apple in the dropdown example. Check index 0 and export A. Separately, try a centered field with the registered font and resize a field to check its border and background. |
| Fonts and languages | Repeat the Korean case with a valid font setup. Revisit [#1153](https://github.com/chinapandaman/PyPDFForm/issues/1153) using current APIs and a font with Thai glyphs. Check registration, glyph positioning and viewer substitution separately. Record any missing font or unavailable reference rendering. |
| Barcodes | Read [1087.pdf](../pdf_samples/input/scenario/issues/1087.pdf) without edits. Check each page's `PDF417BarCode1[0]` independently. All eight share a short name but have different values. Preserve each image and its resources. |
| Empty centered fields | Read [PPF-1349.pdf](../pdf_samples/input/scenario/issues/PPF-1349.pdf) without edits. Keep the blank drawings of all 95 centered text widgets whose parent fields have empty values. |

#### Drawings that need repair

For each probe below, reopen the output from all three modes and check the expected value. In generated mode, verify the text in the stream and on screen and check that the decoration survives. Default mode and `need_appearances=True` alone must keep the original stream.

| Probe | Input and operation | Expected value |
| --- | --- | --- |
| Stale text | In `sample_template_filled.pdf`, change only `/V` on `test_2` to `updated`, leaving `/AP/N` drawing `test2`. Fill `test` with `new`. | `updated` |
| Blank drawing | In `sample_template_filled.pdf`, replace the decoded `/AP/N` content of `test_2` with `/Tx BMC EMC`. Keep `/V (test2)`. Read without edits. | `test2` |
| Border without text | In [sample_template_sejda.pdf](../pdf_samples/input/sample_template_sejda.pdf), set `/V (hello)` on the parent field named `date`. Leave its widget's bordered `/AP/N` unchanged. Read without edits. | `hello` |

Run the blank and bordered probes twice, once with `/NeedAppearances` absent from the input AcroForm and once with it true. Use the [visual references](#visual-comparisons) for the untouched checkbox `check_2` on page 2 of the blank probe and the area outside `date` on page 1 of the bordered probe.

### Earlier observations

Use these results to identify changes since the earlier runs. Evaluate candidates against the expected results above and the [preservation checks](#preservation-checks) below.

- **3.4.0 and 7.1.0.** The [Thai report](https://github.com/chinapandaman/PyPDFForm/issues/1153) concerns 3.4.0. The [viewer matrix](../docs/viewers.md) covers 7.1.0. MuPDF clipped the second line and showed the export G instead of Grape. The Korean sample has an invalid font reference.
- **7.2.0, issue example.** Both runs kept both lines without writing an `/AP` for `test`. Generated mode redrew the untouched `test_2` at 11 pt instead of 12 pt, even on a read without edits. Its `/DA` specifies automatic sizing.
- **7.2.0, viewer redraws.** Generated mode wrote no `/AP` for the target fields in `multiline` and `dropdown`. Poppler 26.12.0 and PDFium 159.0.8149.0 still showed both lines and the label **Grape** on screen.
- **7.2.0, missing drawings.** Generated mode dropped all eight barcode appearances and all 95 centered drawings. On page 1 of `1087.pdf`, the original `/V` is `I-140|06/07/24|1` and `/AP/N` draws the image with `/PmdIm0 Do`. Page 1 of `PPF-1349.pdf` still matched pixel for pixel in Poppler 26.12.0 at 144 dpi.
- **7.2.0, blank drawing.** Poppler 26.12.0 at 144 dpi showed `test2` in the input only when `/NeedAppearances` was true. Generated mode cleared the flag and drew `test2` for both inputs. With the flag true, Poppler omitted the border of `check_2` in the input and default output. Generated output matched the reference with the flag cleared. Both drawings and `/AS /Yes` stayed unchanged.

### Preservation checks

First [identify mismatches](#identify-mismatches) and [recognize decoration](#recognize-decoration). For each drawing to preserve, check the [stored drawing](#stored-drawings) and use the [visual reference for its mode](#visual-comparisons).

#### Identify mismatches

Use `assert_valid_appearances` to check structure and record malformed inputs separately. Preserve an existing, structurally valid untouched drawing unless a mismatch is confirmed. Preserve the drawing if the comparison is uncertain or the field has a format action. For example, the `AFNumber_Format` fields in [sample_template_with_full_key.pdf](../pdf_samples/input/sample_template_with_full_key.pdf) can display a number differently from `/V`.

For a field with known display text and no format action, either of these cases confirms a mismatch.

- Readable field text clearly disagrees with the expected display text. For a dropdown, compare with the selected label.
- The display text is nonempty but the drawing shows only decoration or paints nothing. Keep blank drawings for empty values.

Score generated repairs against the expected text and retained decoration. Exclude these repairs from the unchanged drawing and rendering checks.

#### Recognize decoration

1. When the drawing marks variable text with `/Tx BMC … EMC`, inspect the marked section for value content. The background and underline outside it in [soda.pdf](../pdf_samples/input/scenario/tools/soda.pdf) are decoration.
2. Without a marked section, inspect the whole drawing. In these samples, look for border or background rectangles spanning at least 80% of both dimensions of the appearance box (`/BBox`), underlines spanning at least 80% of its width and comb dividers spanning at least 80% of its height. Check the position and field type too. The regularly spaced lines in [PPF-939.pdf](../pdf_samples/input/scenario/issues/PPF-939.pdf) divide comb cells. Length alone cannot distinguish a divider from a barcode stroke.
3. Check for text, XObjects (`Do`), inline images, shading and other painted paths. Keep images and barcodes, including narrow bars drawn with paths. If a mark could represent the value and its role is unclear, preserve the drawing.

#### Stored drawings

In every mode compare the final output after generation and filtering with the original input. Require the original value, unchanged decoded `/AP/N` content and equivalent resources. For state dictionaries, check each drawing and the selected `/AS`. Follow references and compare decoded resource data and drawing properties. Object numbers and compression can change. A missing drawing fails even when the rendered pixels match.

#### Visual comparisons

Use the same viewer, fonts and resolution. Run candidates on the original input and render their output as written. A visible change from the applicable reference fails preservation in default and generated modes.

| Mode | Visual reference for drawings to preserve |
| --- | --- |
| Default | Render the original input with its flag unchanged. |
| `generate_appearance_streams=True` | If the input sets `/NeedAppearances` to true, render a separate copy with only that flag cleared. Record the original viewer redraw separately. Otherwise render the original input. |
| `need_appearances=True` alone | Score the stored drawings and resources. Record viewer redraws separately without counting them as preservation failures. |

## B. Compare approaches

Use the same inputs agreed in A for each approach. Keep experiments isolated from the production branch and dependency declarations. Supply a reproducible patch or revision, instructions and the smallest failing example for each candidate. Give a concrete reason for any approach ruled out before implementation.

Use the [decision criteria in D](#d-decide). All three approaches must pass E6-01. Approach 1 is the focused repair. Approaches 2 and 3 replace qpdf for the fields they draw, so they must also pass E6-02 even when they use only existing dependencies.

1. **Extend the current generator.** Trace [field updates](../PyPDFForm/lib/patterns.py), [output staging](../PyPDFForm/lib/wrapper.py), [appearance filtering](../PyPDFForm/lib/egress.py) and [qpdf generation](../PyPDFForm/lib/pikepdf_adapter.py). Try the smallest repair for the required case. Check what qpdf replaces and what the filter removes. Keeping a drawing that shows the wrong export or a question mark fails the case.
2. **Draw individual widget appearances with existing dependencies.** Try constructing a normal appearance stream using the existing drawing and font adapters. Explain how to identify changed occurrences, including shared fields, property-only edits and newly created widgets. Check whether the output stage has that information. A page overlay or flattened form cannot demonstrate editable output.
3. **Consider a specialized engine for a remaining gap.** Name the failing case first. Compare supported scripts, packaging on supported platforms, installed size, licensing, font redistribution, maintenance and fallback behavior. Prototype a viable candidate against the same cases before recommending adoption.

Explain how each candidate identifies [confirmed mismatches](#identify-mismatches). Account for both qpdf redrawing a widget and [`_remove_unsupported_appearances`](../PyPDFForm/lib/egress.py) deleting its drawing. Prevent both changes for protected drawings or restore the original streams and resources after filtering.

Keep the [backend and transaction boundaries](../docs/dev_internals.md) intact. Document any additional inputs needed by generation and how they affect cache reuse, rollback and retry. Explain how an unsupported field falls back and how to return to the current generator.

## C. Verify independently

Reproduce the candidate from B without relying on its author's screenshots. For each required case record baseline and candidate results side by side.

- **Stored and editable.** Inspect the field tree and each widget independently with a PDF reader. Check values, options, flags, `/AP/N`, bounding boxes and referenced fonts. Use the [shared checks](../docs/dev_test.md#shared-assertions), reopen, change the value and save again. Check interactive edits separately in a target viewer before claiming viewer editability.
- **Visible.** For every field the candidate claims to draw, inspect the stored `/AP/N` itself. Viewer regeneration can hide a missing or incorrect stream, as in the [multiline and dropdown examples](#earlier-observations). Compare Poppler, PDFium and MuPDF screen output, plus the applicable Poppler and PDFium print paths. Include the affected viewer even when it falls outside the harness. Record skipped checks as unverified. Printing to PDF does not test a physical printer.
- **Preserved.** Apply the [preservation checks](#preservation-checks) in all three modes. Check unrelated annotations, repeated reads, shared widgets and retry after failed generation. The corpus comparison in `make viewers` uses default reads. Exercise generated mode separately on relevant corpus samples.
- **Cost.** On the same machine measure identical fills with generation enabled, including first and repeated reads, elapsed time, peak memory, output bytes and font and object counts. Report run counts, variation, dependency differences and resource limits. Follow the [workload guidance](../AGENTS.md#resource-intensive-workloads). The [standard benchmarks](../docs/dev_benchmark.md#compare-two-versions) check broader regressions with default settings. They do not measure generation directly. Compare matched environments with `make benchmark` and `make compare-benchmarks`. Report incompatible environments separately.

## D. Decide

| Decision | Proceed only when | Otherwise |
| --- | --- | --- |
| E6-01 · Broader generation | A confirmed workflow improves across the agreed renderers, required cases pass and fields remain correct and editable | Keep the documented policy. Record the unmet case or missing evidence and what could change the decision. |
| E6-02 · Replace the generator | A candidate meets the same requirements and demonstrates a material advantage over the best focused repair, with acceptable costs and a rollback path | Retain the existing backend. State whether a smaller change is worthwhile. |

Record the maintainer's decisions separately from recommendations. If proceeding, propose the smallest independently reviewable change, its acceptance tests and remaining exclusions. Follow the [pull request requirements](../docs/dev_changes.md) for subsequent implementation. Leave issue closure, defaults, dependency adoption and release timing to the maintainer.

## Handoff

Return this report to the maintainer or add it to [#2286][issue] when authorized. Include enough detail to reproduce the result without access to the original machine.

- **Task and environment** with the baseline and candidate revisions, OS, Python, PDF dependency versions (including qpdf) and renderer versions.
- **Reproduction** including commands, input paths, available fonts, appearance settings and any local changes.
- **Results** with one row per case, mode and viewer. Include the stored value, appearance, visible result, edit outcome and cost where measured.
- **Limitations** including missing evidence, failed attempts and skipped checks with reasons.
- **Recommendation** including the next task, any blocking decision and who confirmed the scope.

[issue]: https://github.com/chinapandaman/PyPDFForm/issues/2286
[group]: 2026-10-10-PyPDFForm-Action-Plan-by-Effort-Level.md#group-6--conditional-redesign-or-rewrite
[outcome]: 2026-10-10-PyPDFForm-Action-Plan-by-Effort-Level.md#outcome-of-the-appearance-investigation
