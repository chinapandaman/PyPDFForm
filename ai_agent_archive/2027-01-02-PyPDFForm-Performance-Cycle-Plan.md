# PyPDFForm performance cycle plan

**January 2, 2027 · Proposed against `d6818dcd`**

Start with image fills and repeated page extraction. These showed the clearest improvements in the [Python performance audit](2027-01-02-PyPDFForm-Python-Performance-Audit.md). Then measure and improve automatic text fitting. Evaluate the two merge ideas separately. Reusing parsed styles showed a small saving on repetitive inputs. The cost of removing intermediate writes still needs measurement.

The goal is to make existing calls faster while preserving the Python API, CLI, default installation, output and error behavior. A user who installs PyPDFForm today should be able to run the same program after this cycle. Report the benefit of any optional dependency separately from improvements everyone gets.

## Work in order

Each row is a proposed issue. The order reflects priority. Independent items can proceed when their prerequisites are met. The last column names the evidence needed to close each issue.

| Step | Proposed issue title | Depends on | Completion evidence |
| --- | --- | --- | --- |
| [A](#a-record-the-active-reportlab-encoder) | Record the active ReportLab encoder in benchmark results | — | Comparisons detect different encoder environments |
| [B](#b-verify-optional-image-acceleration) | Verify and document optional acceleration for image fills | A | Tested installation guidance or a documented reason to defer it |
| [C](#c-copy-cached-text-widgets-selectively) | Reduce the cost of copying cached text widgets | — | Faster warm extraction with independent widget state |
| [D](#d-measure-automatic-text-fitting) | Add a repeatable benchmark for multiline fields at automatic font size | — | Checked short, long and unbroken text workloads |
| [E](#e-reuse-text-measurements) | Reuse text measurements while fitting multiline fields | D | Faster long fills with identical output, or measurements supporting a decision to stop |
| [F](#f-evaluate-reuse-of-parsed-styles) | Evaluate bounded reuse of parsed default appearances | — | Repeated comparisons on shared and varied styles, with a decision |
| [G](#g-trace-repeated-work-in-merges) | Trace repeated reads, copies and writes during form merges | — | A measured candidate for removing one pass, or a stopping decision |
| [H](#h-remove-one-redundant-merge-pass) | Remove one redundant merge pass identified by profiling | Positive result from G | Fewer passes and faster merges with unchanged inputs and output |
| [I](#i-verify-the-combined-result) | Verify the combined performance gains against the start of the cycle | A–G and any accepted follow-ups | Before and after results with costs, limitations and deferred work |

Create H only after G identifies the exact pass. Name it in the issue title. If F supports a code change, open a separate implementation issue using F's criteria. [Issue and PR guidance](../docs/dev_intro.md#creating-issues) applies when turning these proposals into work.

## How to decide whether a change helps

Use the [benchmark guide](../docs/dev_benchmark.md) and the [pull request requirements](../docs/dev_changes.md). The following are proposed decisions for this cycle.

* **Compare the same workload.** Run `make check-zlib` first. Use the same machine, runner, dependency versions, encoder, inputs and harness on both revisions. Use `make benchmark` with [the checkout and output options](../docs/dev_benchmark.md#compare-two-versions) for each revision and `make compare-benchmarks` for matched results. Keep profiling and output checks outside the timed runs.
* **Name the primary result before optimizing.** Report absolute time saved, median percentage change, ranges and peak memory for cold and warm runs. Use the default run counts for acceptance. Repeat with the order reversed when ranges overlap or the saving is near the reported 4.5% variation. Defer a change if the primary benefit disappears on repetition. Keep timing assertions out of unit tests.
* **Check costs elsewhere.** Run the complete comparison against `master` for library changes and include it in the PR. Preserve the existing [budgets](../docs/dev_benchmark.md#budgets), including memory, output size, parses, writes and resource counts. Follow the guide's exception process for any proposed tradeoff. A passing budget alone shows no speedup.
* **Keep behavior stable.** Run focused tests first, then `make test-all` with 100% coverage and `make linting` as the guide specifies. Keep [expected PDF checks](../docs/dev_test.md#comparing-with-expected-pdfs) intact. Investigate changed bytes before accepting a result. Leave sample regeneration and visual comparisons to the maintainer unless delegated.

## A. Record the active ReportLab encoder

**Why.** The [image measurements](2027-01-02-PyPDFForm-Python-Performance-Audit.md#image-encoding) differed by about 85 ms with identical reported dependency versions. The benchmark can currently attribute a change of that size to the wrong revision.

In [the benchmark runner](../scripts/benchmark.py), capture the encoder selected by ReportLab in the measured process and the installed accelerator version if present. Distinguish the Python implementation, an active accelerator and an unknown implementation. Report disabled ASCII85 separately. Avoid inferring use from package installation alone. Collect the information outside the timer and check that workers agree.

**Done when** matching results compare normally, a changed encoder or accelerator version gives an actionable mismatch, and results missing the new information request a remeasurement when compared to a new run. Exercise each case, including an installed but inactive accelerator. Update the [comparison instructions](../docs/dev_benchmark.md#compare-two-versions). Keep the existing workload definitions and historical baseline intact.

## B. Verify optional image acceleration

**Why.** Both image paths were faster with ReportLab's `accel` extra. They shared one JPEG and one local environment.

1. At one commit, prepare two isolated environments with the same dependency versions. Enable ReportLab's extra in only one. Confirm the encoder in each measured process. For this intentional environment difference, present the two raw benchmark summaries side by side. Keep A's check for comparing revisions enabled.
2. Repeat `image_and_text` and `draw_image_and_text`, then all nine existing tasks. Add focused checks with the transparent PNG, small icon and vertical JPEG. Cover button retention, page drawing, aspect ratio, soft masks, refill after reopening and shared images. Use [image behavior tests](../tests/behavior/test_fill_images.py), [image copies](../tests/behavior/test_image_copies.py) and [snapshots](../tests/snapshots/test_fill_image.py).
3. Verify installation and output with the oldest and newest supported Python and ReportLab versions where available. Record the OS, versions, whether a build was needed and which encoder ran. Keep performance comparisons on Linux or macOS. For other systems distinguish installation and correctness checks from timing results.

Because A rejects this pair, check every applicable [budget](../docs/dev_benchmark.md#budgets) by hand from the two JSON files. Use the default run counts and unrounded values, with the normal installation as the control. Report the following results side by side for cold and warm runs.

* Compare median time against each task's limit and median peak memory against +5%.
* For `worker`, check only warm median time and use the last run for memory. Allow +5% each for peak memory and, where available, memory in use.
* For all tasks, allow +1% for maximum output size and no increase in the maximum of each count.

**Done when** the evidence identifies where acceleration works, where it falls back and which combinations remain unverified. If the gain repeats with matching output and all applicable budgets pass, add an opt-in example to [Installation](../docs/install.md) for verified environments, including how to check it. If the extra changes output, proves unreliable or breaks a budget, record the cases and defer the recommendation. Leave default dependencies and the CLI install path unchanged.

## C. Copy cached text widgets selectively

**Primary result.** Reduce warm `extract_100` time. The [experimental copy](2027-01-02-PyPDFForm-Python-Performance-Audit.md#copying-cached-widgets) saved 10.18 ms. Check `extract_10`, `extract_50` and cold runs for small-input and first-use costs.

Limit the change to prototype copies returned by [build_widgets](../PyPDFForm/_lib/operations/inspect.py). Define which state is immutable and which must be copied. Preserve aliases within a copy, including the held, current and recorded PDF values. Give each wrapper independent mutable state and preserve PDF string metadata. Keep the existing deep copy for unsupported shapes. Leave live wrappers, pending edits and writer inspection on their existing paths.

**Done when** two wrappers opened on the same bytes can independently edit, fail, retry and reopen without changing the other wrapper or a third cache hit. Test hook queues, committed values, mutable metadata, mixed widget types, short and full names, and cache clearing and disabling. Extend [cache tests](../tests/behavior/test_cache.py) and [page tests](../tests/behavior/test_pages.py). Verify the warm saving with the normal image encoder held fixed and check worker memory. Drop the shortcut if its safety depends on an exhaustive list of current attributes without a safe fallback for new ones.

## D. Measure automatic text fitting

**Deliverable.** Reproduce the [multiline experiment](2027-01-02-PyPDFForm-Python-Performance-Audit.md#fitting-multiline-text) through the project benchmark harness. Make the cases selectable with `--task` and keep the default nine tasks comparable. Document how to select the new cases for comparisons.

Build a deterministic one-page input with pikepdf, ten 250 × 50 point multiline text fields, Helvetica and size zero. Use separate cases for 80, 400 and 1,200 characters of prose and a 400-character unbroken word. Fix the text and vary the initial digit by field. Time opening, filling with generated appearances and writing. Use the usual fresh processes and warm repeats.

Run each case twice on unchanged code with the default run counts. Record both sets of measurements in D's PR and leave the guide's [baseline](../docs/dev_benchmark.md#baseline) intact.

For each case, calculate how much the slower median exceeds the faster one, separately for cold and warm runs. Multiply the larger percentage by 1.5 to leave room for timing noise. Keep the default +10% time budget if it covers that result. Otherwise round up to the next whole percentage point, set the limit in `SHORT_TIME_BUDGETS` and add just the limit to the [Budgets table](../docs/dev_benchmark.md#budgets). For example, 9% variation gives a +14% budget. Keep the default limits of +5% peak memory, +1% output size and no increase in counts.

**Done when** the checker independently verifies values, field geometry, chosen size, line breaks, clipping and valid appearances after reopening. Confirm it rejects an output with a missing line or wrong size even when the field value is correct. Verify that `make compare-benchmarks` checks every new case against its budgets.

## E. Reuse text measurements

**Primary result.** Reduce cold time for D's 400- and 1,200-character prose cases. Report the unbroken word separately and protect short text and fixed-size fields.

In [variable_text.py](../PyPDFForm/_lib/appearance/variable_text.py), reuse measurements within one fit. Try counting lines without constructing every rejected layout. Keep the width and line-break rules shared with drawing. Preserve decimal precision, the half-point search, the minimum size, explicit breaks, repeated spaces and over-wide glyphs. Keep the existing path wherever the same measurement cannot be guaranteed. Avoid retaining caller text beyond the operation.

**Done when** D shows repeatable savings and the existing [multiline](../tests/behavior/test_generated_multiline.py) and [Unicode](../tests/behavior/test_generated_unicode.py) tests pass, including the linear width-lookup check. Cover exact-fit boundaries, fractional widths, composite fonts, Thai clusters and fallback glyphs. Check the chosen lines and placement after reopening, plus borders and untouched appearances under the [appearance rules](../docs/dev_internals.md#generated-appearances).

Close E with the measurements and leave the implementation unchanged if the cold saving fails to repeat on either the 400- or 1,200-character prose case, or if preserving identical output requires the existing path for most fonts.

## F. Evaluate reuse of parsed styles

**Decision.** Is the [roughly 5% merge saving](2027-01-02-PyPDFForm-Python-Performance-Audit.md#parsing-field-styles) repeatable after accounting for cache costs and more varied forms?

Count calls, distinct inputs and retained bytes separately for strict and relaxed [default appearance parsing](../PyPDFForm/_lib/pdf/default_appearance/syntax.py). Run `merge_10`, `merge_100`, `style_fill_write` and `worker` with and without reuse. Repeat the merge comparison on forms with varied font names, sizes and colors. Try reuse scoped to one operation first. For process-wide reuse follow the [shared cache rules](../docs/dev_code.md#caching), including eviction, clearing and disabling. Recheck the hit rate under those limits. The experimental 64-entry cache is only a reference point.

**Done when** repeated comparisons in both orders support a decision. Proceed only if the merge saving persists with safe bounds and varied inputs stay within budget. A follow-up must keep cached operations and operands immutable, distinguish parsing modes, preserve error context and avoid retaining PDF objects. Test malformed strings, escaped names, comments, inherited styles and successive edits in [default appearance tests](../tests/behavior/field_tree/test_default_appearance.py). If the result depends on bypassing cache controls, stop here.

## G. Trace repeated work in merges

**Question.** Which intermediate serialization causes enough downstream work to justify removing it? The [write inventory](2027-01-02-PyPDFForm-Python-Performance-Audit.md#repeated-pdf-processing) accounts for 301 writes, but writing alone took only 6.5% of the large merge profile.

Trace font registration, staging, collision resolution, copying and final output separately. Record opens, clones, graph discovery, widget rebuilding and writes by caller. Start with `merge_10` and confirm the pattern on `merge_100`. Vary one feature at a time using unique names, no queued styles and no custom font. Distinguish work already completed by the caller from work inside [PdfArray._merge](../PyPDFForm/_lib/wrapper/pdf_wrapper.py). Use uninstrumented timings for each control.

**Done when** the issue records which pass can be avoided, what reads it triggers, which state must survive and what an isolated trial saves. Prefer a pass internal to merge, such as reopening a just-renamed input. Preserve the ability to inspect or write each input immediately after font registration. If no safe trial improves total time, close with the measurements and omit H.

## H. Remove one redundant merge pass

**Scope.** Implement only the pass selected by G. Name the old and new call paths and expected count reduction before editing. Keep the original readers read-only and give the destination ownership of its objects. Reuse the [copying rules and preservation matrix](../docs/dev_internals.md#copying-between-documents). Avoid retaining all input writers merely to save a read.

**Done when** both merge sizes show the intended count reduction where applicable and the targeted workload is faster within the memory budget. Check name mappings, duplicate rejection, queued changes on source wrappers, empty inputs, slices, calculation order, named actions, font collisions, encryption and version selection. Test failure and retry. Run [merge tests](../tests/behavior/test_merge.py), the adjacent merge and slice suites, and the [corpus and operation sequences](../docs/dev_test.md#operation-sequences). Verify the result independently after reopening.

## I. Verify the combined result

Use the final harness against both `d6818dcd` and the final cycle commit in separate checkouts. Remeasure both on the same host with the normal installation. Repeat for the optional accelerator if B recommends it, keeping the same encoder on both revisions in each pair. Include D's tasks separately and check worker resident memory on Linux when available.

For example, run these commands from the final checkout with the starting commit checked out at `/tmp/PyPDFForm-cycle-start`. Use separate filenames for each additional comparison.

```sh
make check-zlib
make benchmark ARGS="--source /tmp/PyPDFForm-cycle-start --output temp/cycle-start.json"
make benchmark ARGS="--output temp/cycle-end.json"
make compare-benchmarks BEFORE=temp/cycle-start.json AFTER=temp/cycle-end.json
```

**Done when** a closing summary links the actual issues and commits, gives before and after medians and ranges, and identifies any changes in memory, PDF size, opens, writes or resources. Distinguish improvements available by default from optional ones. Record unsuccessful experiments and remaining gaps. Measure the combined result directly because several changes affect the same calls. Keep the [published benchmark baseline](../docs/dev_benchmark.md#baseline) as its original snapshot.
