# PyPDFForm Python performance audit

**January 2, 2027 · Measured on `master` at `d6818dcd`**

The largest repeatable saving was **about 85 ms per image fill** on the sample JPEG. ReportLab's optional accelerator delivered it while reducing peak memory. Two changes inside PyPDFForm also look promising. Copying cached text widgets more selectively saved 10 ms when extracting a page from a previously opened 100-page form. Reusing word widths saved 25 ms when fitting ten long paragraphs.

Merging 100 forms took the longest, about 1.6 seconds. The audit traced 299 intermediate writes to three operations. How many can safely be removed, and what that would save, remain open questions.

The [performance cycle plan](2027-01-02-PyPDFForm-Performance-Cycle-Plan.md) turns these findings into proposed work. All experiments used temporary copies. The measurements describe one machine and one revision.

## Where the time went

These are the nine [project benchmarks](../docs/dev_benchmark.md#tasks) with the normal installation. Time is the median in milliseconds. Each pair gives **cold / warm** results. A cold run starts in a fresh process. A warm run repeats the operation with the same inputs in that process. The worker changes the fill data on every turn.

Some profiling overlapped this initial run, which also served as the control for the full-suite accelerator comparison. That overlap may have inflated the control times.

| Task | Time (ms) | PDF opens | PDF writes |
| --- | ---: | ---: | ---: |
| `style_fill_write` | 546.31 / 450.09 | 9 / 4 | 5 / 3 |
| `image_and_text` | 149.38 / 127.50 | 5 / 3 | 3 / 3 |
| `draw_image_and_text` | 157.86 / 134.00 | 8 / 5 | 4 / 4 |
| `extract_10` | 24.16 / 3.28 | 10 / 2 | 2 / 1 |
| `extract_50` | 93.38 / 10.06 | 10 / 2 | 2 / 1 |
| `extract_100` | 178.63 / 18.80 | 10 / 2 | 2 / 1 |
| `merge_10` | 161.31 / 152.35 | 148 / 147 | 31 / 31 |
| `merge_100` | 1,585.63 / 1,565.38 | 1,408 / 1,407 | 301 / 301 |
| `worker` | 546.68 / 476.03 | 9 / 4 | 5 / 3 |

The counts include in-memory operations. For example, a writer that opens a reader counts as an open. The three extraction tasks each request only the first page. Their counts stay constant while the time grows with the number of fields in the input. Merging shows a different pattern. Repeating the largest merge avoids just one open.

The styled fill and worker use the same [eight-page form](../pdf_samples/input/scenario/issues/1087.pdf) with 254 fields. Both image tasks use the [image field template](../pdf_samples/input/sample_template_with_image_field.pdf). The harness generates the other forms with pikepdf. Each merge input has one page, the same ten field names and the same custom font. That makes collisions and style repetition common.

The focused comparisons below used fresh controls without profiling. That accounts for small differences from the table above. Percentages use unrounded medians. Profile percentages include time in called functions, so they can overlap.

## Image encoding

Both image tasks fill the same seven-field form with the same 773,900-byte JPEG. One keeps the image button. The other draws the image on the page and removes the field. ReportLab's Python ASCII85 encoder took **64–78%** of profiled time across the two tasks and cache states.

| Task | Control (ms) | With `rl_accel` (ms) | Time saved | Peak memory before → after (MiB) |
| --- | ---: | ---: | ---: | ---: |
| Fill, cold | 147.63 | 63.87 | 56.7% | 102.5 → 94.9 |
| Fill, warm | 126.79 | 41.59 | 67.2% | 112.2 → 104.5 |
| Draw, cold | 159.80 | 75.06 | 53.0% | 101.1 → 93.5 |
| Draw, warm | 135.79 | 49.95 | 63.2% | 115.0 → 107.3 |

ReportLab 5.2.0 declares the `accel` extra. The experiment made `rl_accel` 0.9.3 available before importing ReportLab and verified that the measured process selected its encoder. The [benchmark script](../scripts/benchmark.py) records ReportLab's version but currently omits the selected encoder. Two runs can therefore appear to have the same dependencies while doing very different work.

The full-suite comparison reused the initial run as its control, so profiling overlapped part of the control. With the accelerator, image times fell by 53.1–67.4% and image peak memory by 6.7–7.5%. All nine tasks met every applicable [budget](../docs/dev_benchmark.md#budgets). Worker peak memory ended at 115.6 MiB versus 115.7 MiB in the control. Use the focused results above to estimate the image speedup. This evidence covers the tested installation and JPEG. Other ReportLab versions, image formats and platforms need verification.

Two alternatives had drawbacks. Substituting `base64.a85encode` in a separate experiment reduced time by 36–46% but increased peak memory by **6.6–18.8%**, breaking the 5% limit in all four cases. Disabling ASCII85 changed PDF bytes in a preliminary check.

## Copying cached widgets

[build_widgets](../PyPDFForm/_lib/operations/inspect.py) deep-copies cached prototypes so edits belong to the caller. On `extract_100`, deep copying took 5.3% of the cold profile and 59.0% of the warm profile. Each generated page has ten text fields, so opening the largest input prepares 1,000 widgets even when the caller wants one page.

| Task | Control (ms) | Specialized copy (ms) | Time saved | Time ranges | Peak memory before → after (MiB) |
| --- | ---: | ---: | ---: | --- | ---: |
| `extract_10`, cold | 24.24 | 23.64 | 2.5% | Overlap | 61.1 → 61.0 |
| `extract_10`, warm | 3.22 | 2.12 | 34.2% | Separate | 61.1 → 61.1 |
| `extract_100`, cold | 178.97 | 175.20 | 2.1% | Overlap | 78.4 → 77.6 |
| `extract_100`, warm | 18.86 | 8.68 | 54.0% | Separate | 78.4 → 77.6 |

The experiment gave each text widget a copy of its attribute dictionary, hook map and committed state, plus a fresh empty hook queue. It copied the text value once and reused that copy for the widget's current, held and recorded values when they originally referred to the same object. It used generic copying for other widget types. The 100-page warm runs took 18.62–19.16 ms before and 8.37–8.98 ms after. The cold results are inconclusive.

This shortcut relied on the simple state of the generated widgets. A general solution must account for mutable attributes, PDF object metadata and shared references. The experiment also enabled the standard-library encoder described above. The extraction inputs contain no images.

## Fitting multiline text

The standard tasks do not stress [automatic text fitting](../PyPDFForm/_lib/appearance/variable_text.py). At size zero, the library tries sizes from 12 down to 4 points in half-point steps. It repeatedly measures words and constructs wrapped lines. The experiment measured words once, counted lines at each size and constructed the final lines at the chosen size.

| Text in each of ten fields | Current (ms) | Reuse widths (ms) | Time saved |
| --- | ---: | ---: | ---: |
| 80 characters of prose | 10.47 | 10.47 | <0.1% |
| 400 characters of prose | 18.50 | 13.77 | 25.5% |
| 1,200 characters of prose | 46.32 | 21.47 | 53.6% |
| 400 characters without spaces | 55.07 | 17.17 | 68.8% |

The input was one generated page with ten 250 × 50 point multiline Helvetica fields, each with `/Helv 0 Tf 0 g`. These were the values for field indices 0 through 9.

```python
phrase = "Please include the dates, locations and details for each person on the application. "
prose = {
    length: [str(index) + (phrase * 20)[: length - 1] for index in range(10)]
    for length in (80, 400, 1200)
}
unbroken = [str(index) + "W" * 399 for index in range(10)]
```

The timed operation opened the bytes, filled the fields with `generate_appearance_streams=True` and wrote to memory. Each variant ran 12 times in rotating order with caches cleared and garbage collected before timing.

All timed PDFs matched the reference bytes. The reference reopened with the requested values and valid text appearances. This was a single-process experiment with integral metrics and one ASCII paragraph per field. It gives no estimate for fractional metrics, multiple paragraphs, composite fonts or Thai text. It also lacks a separate peak-memory measurement for each variant.

## Parsing field styles

The 10-form merge called the [default appearance parser](../PyPDFForm/_lib/pdf/default_appearance/syntax.py) 1,310 times for four distinct strings. The styled fill called it 1,701 times for twelve. Parsing took about 5% of merge profiles and under 2% of styled fill profiles.

| Task | Control, cold / warm (ms) | Reuse parses, cold / warm (ms) | Time change, cold / warm |
| --- | ---: | ---: | ---: |
| `merge_10` | 162.06 / 153.12 | 153.49 / 145.73 | −5.3% / −4.8% |
| `merge_100` | 1,578.51 / 1,569.18 | 1,496.38 / 1,484.16 | −5.2% / −5.4% |
| `style_fill_write` | 551.30 / 450.31 | 545.63 / 457.71 | −1.0% / +1.6% |

The experiment kept up to 64 results for strings of at most 128 characters, keyed by text, operation context and parsing mode. It passed the benchmark budgets. Only the 10-form merge had separate timing ranges in both cache states. The [benchmark guide](../docs/dev_benchmark.md#compare-two-versions) reports up to 4.5% variation in short comparisons of unchanged code. Repeat these measurements before adding complexity. The experimental cache bypassed `CacheControl` and returned lists that callers could mutate.

## Repeated PDF processing

In cold profiles, pypdf's `read_object` and its callees accounted for 47.3% of the large merge, 47.2% of the styled fill and 58.1% of the large extraction. These include lazy reads. Removing a call that opens a PDF may shift work to a later operation.

The cold `merge_100` profile identified every call to the adapter's `write_pdf`.

| Caller | Writes | Purpose |
| --- | ---: | --- |
| [register_font_acroform](../PyPDFForm/_lib/operations/font.py) | 100 | Register the custom font on each input |
| [trigger_widget_hooks](../PyPDFForm/_lib/operations/style/hooks.py) | 100 | Apply the queued field styles |
| [rename_collisions](../PyPDFForm/_lib/operations/merge.py) | 99 | Write inputs with changed field or font names |
| [merge_pdfs](../PyPDFForm/_lib/pdf/copying/documents.py) | 1 | Assemble the merged document |
| [sync_acroform_fields](../PyPDFForm/_lib/operations/output.py) | 1 | Synchronize fields on output |

All 301 writes together accounted for 6.5% of profiled time. The larger opportunity may be avoiding the reads, clones and inspections around intermediate writes. Font registration happens before the caller asks for a merge, and the caller can use the individual forms in between. The count alone cannot establish which passes are redundant.

## How the audit was run

* **Environment.** Apple M4, 10 CPUs, 24 GiB RAM, macOS arm64, CPython 3.14.11, standard zlib 1.2.12, qpdf 12.4.4, pypdf 7.4.2, pikepdf 10.21.0, ReportLab 5.2.0, Pillow 13.0.0, fontTools 4.69.1 and cryptography 51.0.1. The local virtual environment passed `make check-zlib`. macOS reports peak memory here. Current resident memory is available only on Linux.
* **Timing.** The unmodified harness ran through `make benchmark` and `make compare-benchmarks`. Full runs used five fresh processes per ordinary task and one 50-turn worker. Focused image and extraction comparisons used seven processes per task, and style comparisons used five. Imports and validation were outside the timer. Some profiling overlapped the initial full run. The focused comparisons used fresh controls and unprofiled timings.
* **Validation.** The original library reopened distinct outputs using the [benchmark checks](../docs/dev_benchmark.md#checks), including Poppler rendering for image placement. Separate byte comparisons matched on both image tasks and the 10- and 100-page extractions. Focused pytest runs passed 140 tests with the accelerator, 65 with the copying and encoding experiment and 201 with style reuse. The sets overlap. Existing padding and image-mask warnings appeared in control and comparison runs. The full test suite and cross-platform checks remain for production changes.
