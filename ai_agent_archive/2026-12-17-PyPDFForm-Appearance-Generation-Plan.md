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
| `existing` and `untouched` | Check `test_2` after a read without edits and after filling `test` on page 1. Compare the rendering with the input in default and generated modes. With `need_appearances=True` alone, compare the stored drawing and resources. See [preservation checks](#preservation-checks). |
| Stale drawing (separate probe) | In a copy of `sample_template_filled.pdf`, set only `/V` on `test_2` to `updated`, leaving `/AP/N` drawing `test2`. Fill `test` with `new`. All modes must reopen with `updated`. Generated mode must draw `updated`. The other two modes keep the original stream. |
| `winansi`, `font`, `center`, `right`, `comb`, `created` | Check accents, registered font, alignment, one letter per cell, border and background. Also combine the registered font with centering and try a resize. These combinations need separate probes. |
| `korean` and [#1153](https://github.com/chinapandaman/PyPDFForm/issues/1153) | The Korean sample has an invalid font reference. Compare a valid font setup. The Thai report concerns 3.4.0. Use current APIs and a font with the needed glyphs, and check registration, glyph positioning and viewer substitution separately. Report missing fonts or an unavailable reference rendering. |
| `visibility` and malformed inputs | Check screen versus print visibility and checkbox states. Compare against the current baseline, including known limitations. |

Start with multiline text and the dropdown because the earlier viewer checks found incorrect visible content. Demand for a particular script, shaping or fallback needs its own evidence. Record which cases are required, which guard against regressions and which are exploratory.

### Preservation checks

An untouched appearance is valid for preservation when it passes the structural checks in `assert_valid_appearances` and shows the field's current display text. For a dropdown, check the selected label even when its export value differs. The stale drawing above passes the structural checks alone. Record malformed inputs separately.

For `untouched`, use page 2 of [sample_template_filled.pdf](../pdf_samples/input/sample_template_filled.pdf) (`FILLED` in `scripts/viewers.py`). Check that every mode keeps the value `test2`.

- **Default and generated modes.** Render the input and output with the same viewer, fonts and resolution. Compare the `untouched` crop. A visible change fails preservation. In Poppler 26.12.0 at 144 dpi, default mode matched the input. Generated mode drew smaller text. Restoring the original normal appearance in a test copy made the crop match.
- **`need_appearances=True` alone.** Require unchanged decoded `/AP/N` content and resources. Record viewer redraws without counting them as preservation failures. Poppler changed the crop even though both checks passed. Clearing `/NeedAppearances` in a test copy made the crop match. Keep the flag enabled when testing candidates.

## B. Compare approaches

Use the case list from A. Keep experiments isolated from the production branch and dependency declarations. Supply a reproducible patch or revision, instructions and the smallest failing example for each approach. An approach ruled out before implementation needs a concrete reason.

Apply **E6-01** to all three approaches. Approach 1 keeps qpdf responsible for drawing and serves as the focused repair. Approaches 2 and 3 replace qpdf for the fields they draw, even when they use only existing dependencies. Both must also pass **E6-02** in [D](#d-decide), including a material advantage over the best focused repair and a rollback path.

1. **Extend the current generator.** Trace [field updates](../PyPDFForm/lib/patterns.py), [output staging](../PyPDFForm/lib/wrapper.py), [appearance filtering](../PyPDFForm/lib/egress.py) and [qpdf generation](../PyPDFForm/lib/pikepdf_adapter.py). Try the smallest repair for the required case. Check what qpdf replaces and what the filter removes. Keeping a drawing that shows the wrong export or a question mark fails the case.
2. **Draw individual widget appearances with existing dependencies.** Try constructing a normal appearance stream using the existing drawing and font adapters. Explain how to identify changed occurrences, including shared fields, property-only edits and newly created widgets. Check whether the output stage has that information. Preserve valid untouched appearances. A page overlay or flattened form cannot demonstrate editable output.
3. **Consider a specialized engine for a remaining gap.** Name the failing case first. Compare supported scripts, packaging on supported platforms, installed size, licensing, font redistribution, maintenance and fallback behavior. Prototype a viable candidate against the same cases before recommending adoption.

Apply the [preservation checks](#preservation-checks) to every candidate. If qpdf redraws a valid untouched appearance, prevent the redraw or restore the original stream and resources. In generated mode, regenerate stale drawings from the current value. Explain how the candidate distinguishes the two cases and how it handles uncertain matches.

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
