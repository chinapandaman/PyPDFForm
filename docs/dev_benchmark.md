# Benchmarks

The benchmarks measure how much time and memory complete workflows take, and what they write. They are run by hand on Linux or macOS, and CI doesn't run them.

## Tasks

| Task | What it does | Input |
| --- | --- | --- |
| `style_fill_write` | Sets the font, font size, and font color of every text field, and fills every text field, checkbox, and dropdown | `scenario/issues/1087.pdf`, with 8 pages and 254 fields |
| `image_and_text` | Fills an image field, which keeps its widget and shows the image, the text fields, and the checkboxes | `sample_template_with_image_field.pdf`, with 3 pages and 7 fields |
| `draw_image_and_text` | Fills the same fields, with `draw_on_page` on the image field, which draws the image on the page and removes the field | The same as `image_and_text` |
| `extract_10`, `extract_50`, `extract_100` | Extracts the first page | A generated form with that many pages and 10 text fields per page |
| `merge_10`, `merge_100` | Sets a custom font on every field, then merges the forms | That many generated one-page forms, each with the same 10 field names |
| `worker` | Repeats `style_fill_write` in one process, with new data each time | The same as `style_fill_write` |

The first two inputs are in `pdf_samples/input/`. The generated forms are built with pikepdf rather than PyPDFForm, so a change to PyPDFForm doesn't change them.

Every task opens its inputs, does its work, and writes a file. Importing PyPDFForm isn't timed.

### Cold and warm runs

* A **cold** run is the first run in a new Python process, so PyPDFForm's caches are empty. The operating system may still have the files cached.
* A **warm** run is the second run in that process, with the same inputs and data.

By default, each task except `worker` runs in 5 processes, which gives 5 cold and 5 warm runs. `worker` runs 50 times in one process. Its first run is cold, and the other 49 are warm.

Each run except those of `worker` starts with a garbage collection, which isn't timed. Without it, objects left over from importing PyPDFForm or from the cold run can make Python collect garbage during the next run, so its time would depend on how many objects other code created. A collection that the run's own work starts is still timed. `worker` doesn't collect between runs, so like a long-running process, it pays for the garbage of the runs before.

### Measurements

| Measurement | Meaning |
| --- | --- |
| Time | How long the run took |
| Peak memory | The most memory the process has used so far, including Python and the libraries. A warm run's peak includes the cold run before it. |
| Memory in use | The memory in use when the run ended. It is only measured on Linux. |
| Output size | The size of the output in bytes |
| Parses | How many times pypdf or pikepdf opened a PDF |
| Writes | How many times pypdf, pikepdf, or ReportLab wrote a PDF |
| Objects | The number of PDF objects in the output |
| Fonts, Font files, Images, Form XObjects | How many of each the output has |

### Checks

Each distinct output is reopened and checked outside the measured process, so the checks don't affect the measurements. They check that:

* Every field has the right name, value, type, flags, position, and size, and the form lists it.
* Styled fields have the right font, font size, and font color.
* Every page has the same text as its input.
* A filled image field keeps its widget, and the pages draw what they drew. Its normal appearance paints the image by invoking the field's icon, the Form XObject in `/MK/I`. The image covers the field's box inside the border, isn't turned or mirrored, has the right pixels, and can be seen when Poppler draws the page.
* An image drawn on the page covers its field's box exactly and passes the same checks of its pixels, placement and visibility. Other images are drawn as before.
* An extracted page has no content of the other pages.
* The structure of the PDF is valid.

If a check fails, the benchmark stops, saves no results, and keeps the output.

## Run the benchmarks

Before you run them:

* Run `make check-zlib`, and choose the environment as for [tests](dev_test.md#expected-pdf-environment).
* Install `pdftoppm`, which is part of [Poppler](https://poppler.freedesktop.org/) and is in the development container. Only `image_and_text` and `draw_image_and_text` need it, so a run of every task needs it too.
* Keep Python's assertions on, since the checks use them. The benchmarks stop if `PYTHONOPTIMIZE` is set or Python runs with `-O`.
* Close other programs.

Then run:

```shell
make benchmark
```

This prints the results as tables and saves every run to `temp/benchmark.json`. Use `ARGS` to change how it runs:

| Option | Meaning |
| --- | --- |
| `--output FILE` | Where to save the results |
| `--source DIR` | The checkout to measure, if not this one |
| `--task NAME` | Run only this task. Repeat it to run several. |
| `--runs N` | The number of processes per task, 5 by default |
| `--repeats N` | The number of runs of `worker`, 50 by default |

## When to compare

Compare two versions:

* **In a pull request**, when it changes how PDFs are opened, filled, styled, merged, split, or written, or how caching works. Compare your branch with `master`.
* **Before a minor or major release.** Compare `master` with the previous release. Several small slowdowns can each meet the budgets but add up.

## Compare two versions

Measure both versions on the same machine, one right after the other. For example, to compare your branch with `master`:

```shell
git worktree add /tmp/PyPDFForm-before master
make benchmark ARGS="--source /tmp/PyPDFForm-before --output temp/before.json"
make benchmark ARGS="--output temp/after.json"
make compare-benchmarks BEFORE=temp/before.json AFTER=temp/after.json
git worktree remove /tmp/PyPDFForm-before
```

To compare with a release, use its tag instead of `master`, such as `v7.0.0`. The merge tasks need PyPDFForm 7.0.0 or later, and `image_and_text` needs 8.0.0 or later, since it checks that the filled image field stays. To compare with a 7.x release, measure both versions with `--task` for each task except `image_and_text`, and the comparison lists it as not compared. `draw_image_and_text` can still be compared, because 7.x releases ignore `draw_on_page` and always draw the image on the page, as that task does.

The comparison stops if the machine, the CPUs the benchmark can use, Python, dependencies, inputs, settings, or tasks are different. The CPUs include container limits on Linux. Results saved before runs started with a garbage collection have different settings, so measure both versions again.

It also stops if ReportLab encoded images differently. ReportLab encodes them as ASCII85 with its own Python code, or with faster code from `rl_accel` when it can import it. The image tasks took [about half as long or less](https://github.com/chinapandaman/PyPDFForm/blob/40b53861/ai_agent_archive/2027-01-02-PyPDFForm-Python-Performance-Audit.md#image-encoding) with `rl_accel`. So before its first run, each measured process records whether ASCII85 is on, which ReportLab's `useA85` setting controls, which encoder ReportLab uses, and which `rl_accel` is installed, even if ReportLab doesn't use it. `make benchmark` prints them after its tables, and stops if two processes differ. The comparison stops if the two results differ in any of them, or if either used an encoder that is neither ReportLab's nor `rl_accel`'s, such as one an experiment substituted. A result saved before encoders were recorded can't be compared with a newer one, so measure its version again.

Otherwise, the comparison shows:

* **Time and memory:** every result. A change is `within variation` if the two sets of runs overlap, and `higher` or `lower` if they don't.
* **The memory of `worker`:** the memory after its last run, and how much it grew since run 2, its first warm run. A range would hide steady growth.
* **Everything else:** only what changed.

Results of `worker` are marked `one process`, because its runs follow each other. They don't show how much separate processes vary.

A few runs can miss each other by chance, so run the benchmarks again before you trust a small change in time or memory. Measuring the same version twice, with three runs each, has shown changes of up to 4.5%.

## Budgets

A budget is how much worse the new version may be than the old one. The comparison checks every budget. If one is broken, it lists it and exits with an error. CI doesn't check the budgets.

| Measurement | Tasks | Budget |
| --- | --- | ---: |
| Time | `extract_10` | +20% |
| Time | `image_and_text` | +15% |
| Time | `draw_image_and_text` | +15% |
| Time | All others | +10% |
| Peak memory | All | +5% |
| Memory in use | `worker` | +5% |
| Output size | All | +1% |
| Parses, writes, objects, fonts, font files, images, Form XObjects | All | No increase |

* Cold and warm runs are checked separately.
* Time and memory use the median of the runs. Everything else uses the highest run. The comparison shows these same values.
* `worker` uses its memory after the last run. Its cold time and memory aren't checked, because there is only one cold run.
* Memory in use has no budget for the other tasks, because it moves too much by chance.
* The limits are for the default number of runs. The comparison says so if there are fewer.
* `extract_10` takes less than 0.3 seconds, so its time varies the most by chance. If only its time breaks a budget, run the benchmarks again. A break that repeats is likely real, since a garbage collection that the run's own work starts is part of its cost.

The budgets leave room for chance. [This page at `6025b5df`](https://github.com/chinapandaman/PyPDFForm/blob/6025b5df/docs/dev_benchmark.md#how-the-budgets-were-chosen) has the measurements they were chosen from, and [#2197](https://github.com/chinapandaman/PyPDFForm/pull/2197) the decisions.

### Break a budget on purpose

A change can be worth breaking a budget. In its pull request:

1. Name each broken budget, the old and new numbers, and why the change is worth it.
2. Add a row to the table below for each broken budget, with the commits that the comparison prints. Name the environment it prints by its letter, or add it to the list with the next letter. Combine rows that differ only in task or cache.

Leave the [baseline](#baseline) as it is. It is a snapshot of one version on one machine, so its rows are never changed one by one. To replace it, measure every task again and update its version, date, and environment too.

Maintainers accept the tradeoff by merging the pull request.

### Accepted tradeoffs

| Pull request | Broken budget | Old and new | Commits | Environment | Why it is worth it |
| --- | --- | --- | --- | --- | --- |
| [#2199](https://github.com/chinapandaman/PyPDFForm/pull/2199) | Fonts of `merge_10`, cold and warm | 11 to 12 | `27dd395e` and `1b898bc8` | A | Fields keep their fonts. The font is the forms' `/Helv`, which merging used to drop. |
| [#2199](https://github.com/chinapandaman/PyPDFForm/pull/2199) | Objects of `merge_10`, cold and warm | 137 to 138 | `27dd395e` and `1b898bc8` | A | It is the font that the row for fonts describes. |
| [#2199](https://github.com/chinapandaman/PyPDFForm/pull/2199) | Fonts of `merge_100`, cold and warm | 101 to 102 | `27dd395e` and `1b898bc8` | A | Fields keep their fonts. The font is the forms' `/Helv`, which merging used to drop. |
| [#2199](https://github.com/chinapandaman/PyPDFForm/pull/2199) | Objects of `merge_100`, cold and warm | 1,307 to 1,308 | `27dd395e` and `1b898bc8` | A | It is the font that the row for fonts describes. |
| [#2202](https://github.com/chinapandaman/PyPDFForm/pull/2202) | Output size of `extract_10`, `extract_50` and `extract_100`, cold and warm | 2,988 to 3,022 | `66a6ed85` and `d010c9c3` | A | Fields keep their fonts. The extracted page has a list of them, which adds 34 bytes. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Output size of `style_fill_write`, cold and warm, and of `worker`, cold | 1,023,256 to 1,212,880 | `135efa32` and `b2c29da6` | A | The output is encrypted, and encrypted text is stored as hexadecimal, which doubles its size. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Output size of `worker`, warm | 1,023,259 to 1,212,883 | `135efa32` and `b2c29da6` | A | The output is encrypted, and encrypted text is stored as hexadecimal, which doubles its size. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Parses of `style_fill_write` and `worker`, cold | 8 to 11 | `135efa32` and `b2c29da6` | A | The input is encrypted. Opening it decrypts it with pikepdf and reads the decrypted copy, and the small PDF that holds the encryption is read once. Warm runs reuse all three. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Writes of `style_fill_write` and `worker`, cold | 4 to 6 | `135efa32` and `b2c29da6` | A | Opening saves the decrypted copy and the small PDF that holds the encryption. Warm runs reuse both. The output is encrypted in a write that happens anyway. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Objects of `style_fill_write` and `worker`, cold and warm | 3,032 to 3,033 | `135efa32` and `b2c29da6` | A | The encryption dictionary is an object of its own. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Memory in use of `worker`, last run | 165.5 MiB to 177.9 MiB | `135efa32` and `b2c29da6` | A | Encrypting makes a new copy of every string and stream as it writes them, so each run leaves more objects for Python to free. Memory levels off about 10 MiB higher after a few runs and then stays flat, so it isn't a leak. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Time of `style_fill_write`, cold | 0.624 s to 0.691 s | `6cc78524` and `f5601c61` | B | The input is encrypted. Opening it decrypts it with pikepdf and reads the decrypted copy, and the output is encrypted as it is written, which added 7.6%. The changes before it, each within its budget, added 2.5%. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Peak memory of `style_fill_write`, cold | 113.5 MiB to 119.4 MiB | `6cc78524` and `f5601c61` | B | Opening the encrypted input decrypts it into a second copy, and encrypting the output makes a new copy of every string and stream as it writes them. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Peak memory of `worker`, last run | 124.9 MiB to 133.2 MiB | `6cc78524` and `f5601c61` | B | It is the memory that the row for memory in use of `worker` describes, measured as peak memory, since memory in use is only measured on Linux. |
| [#2365](https://github.com/chinapandaman/PyPDFForm/pull/2365) | Form XObjects of `image_and_text`, cold and warm | 20 to 22 | `fd2de3e3` and `425ccbe1` | C | The image field stays, so it can be filled again. It shows the image through its icon and a normal appearance that invokes it, which replace the field's three appearances. Drawing the image on the page removed the field and its appearances, as `draw_image_and_text` still does. |

Environments:

* **A:** CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3
* **B:** CPython 3.14.11, Darwin-arm64, Apple M4, 10 CPUs, no CPU limit, 25,769,803,776 bytes of memory, zlib 1.2.12, qpdf 12.4.2, cryptography 51.0.1, fonttools 4.69.1, pikepdf 10.18.4, pillow 13.0.0, pypdf 7.3.1, reportlab 5.1.3
* **C:** CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,033,920 bytes of memory, zlib 1.3.1, qpdf 12.4.4, cryptography 51.0.1, fonttools 4.69.1, pikepdf 10.19.0, pillow 13.0.0, pypdf 7.4.2, reportlab 5.2.0

## Baseline

These are the results for PyPDFForm 7.0.0 at [`619e54a3`](https://github.com/chinapandaman/PyPDFForm/commit/619e54a3435c66dbddc7612e3f9cc2b0508130fe), measured on December 3, 2026. They took about 9 minutes. Time and memory are the median run, and the rest is the highest run. The range follows when the runs differ.

Newer results can differ, since the baseline predates two changes:

* Runs didn't start with a garbage collection.
* There was no `draw_image_and_text`. `image_and_text` drew the image on the page, as `draw_image_and_text` does now.

| Environment | |
| --- | --- |
| Processor | AMD EPYC 7571, 2 CPUs |
| CPUs the benchmark can use | 0, 1, with no container limit |
| Memory | 3.8 GiB |
| System | Linux-x86_64 |
| Python | CPython 3.14.4 |
| zlib | zlib 1.3.1 |
| Dependencies | cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 |
| qpdf | 12.4.2 |

| Task | Cache | Runs | Time | Peak memory | Memory in use |
| --- | --- | ---: | ---: | ---: | ---: |
| `style_fill_write` | cold | 5 | 3.470 s (3.369 s to 3.636 s) | 113.0 MiB (112.9 MiB to 113.2 MiB) | 110.4 MiB (110.4 MiB to 110.5 MiB) |
| `style_fill_write` | warm | 5 | 3.197 s (3.087 s to 3.301 s) | 134.2 MiB (133.4 MiB to 134.2 MiB) | 134.2 MiB (133.1 MiB to 134.2 MiB) |
| `image_and_text` | cold | 5 | 0.677 s (0.666 s to 0.700 s) | 91.8 MiB (91.7 MiB to 91.9 MiB) | 91.8 MiB (91.7 MiB to 91.9 MiB) |
| `image_and_text` | warm | 5 | 0.543 s (0.538 s to 0.557 s) | 99.1 MiB (99.0 MiB to 99.2 MiB) | 99.1 MiB (99.0 MiB to 99.2 MiB) |
| `extract_10` | cold | 5 | 0.277 s (0.274 s to 0.282 s) | 59.8 MiB (59.7 MiB to 59.9 MiB) | 59.8 MiB (59.7 MiB to 59.9 MiB) |
| `extract_10` | warm | 5 | 0.202 s (0.198 s to 0.204 s) | 61.1 MiB (61.1 MiB to 61.2 MiB) | 61.1 MiB (61.1 MiB to 61.2 MiB) |
| `extract_50` | cold | 5 | 2.088 s (2.075 s to 2.142 s) | 86.9 MiB (86.8 MiB to 87.0 MiB) | 86.9 MiB (86.8 MiB to 87.0 MiB) |
| `extract_50` | warm | 5 | 1.118 s (1.099 s to 1.158 s) | 87.0 MiB (86.8 MiB to 87.0 MiB) | 87.0 MiB (86.8 MiB to 87.0 MiB) |
| `extract_100` | cold | 5 | 6.003 s (5.910 s to 6.079 s) | 134.3 MiB (134.1 MiB to 134.4 MiB) | 134.3 MiB (134.1 MiB to 134.4 MiB) |
| `extract_100` | warm | 5 | 2.672 s (2.631 s to 2.719 s) | 134.3 MiB (134.2 MiB to 134.5 MiB) | 134.3 MiB (134.2 MiB to 134.5 MiB) |
| `merge_10` | cold | 5 | 1.151 s (1.129 s to 1.265 s) | 74.0 MiB (73.9 MiB to 74.1 MiB) | 74.0 MiB (73.9 MiB to 74.1 MiB) |
| `merge_10` | warm | 5 | 1.135 s (1.131 s to 1.162 s) | 88.5 MiB (88.5 MiB to 88.7 MiB) | 88.5 MiB (88.5 MiB to 88.7 MiB) |
| `merge_100` | cold | 5 | 14.659 s (14.532 s to 14.950 s) | 184.5 MiB (183.7 MiB to 184.5 MiB) | 184.5 MiB (183.7 MiB to 184.5 MiB) |
| `merge_100` | warm | 5 | 15.434 s (15.116 s to 15.777 s) | 193.0 MiB (192.9 MiB to 193.7 MiB) | 189.8 MiB (184.1 MiB to 193.7 MiB) |
| `worker` | cold | 1 | 3.403 s | 113.1 MiB | 110.6 MiB |
| `worker` | warm | 49 | 3.509 s (3.109 s to 3.961 s) | 163.6 MiB (133.6 MiB to 177.1 MiB) | 163.6 MiB (133.2 MiB to 176.3 MiB) |

| Task | Cache | Runs | Output size | Parses | Writes | Objects | Fonts | Font files | Images | Form XObjects |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `style_fill_write` | cold | 5 | 1,023,256 | 8 | 4 | 3,032 | 11 | 2 | 1 | 238 |
| `style_fill_write` | warm | 5 | 1,023,256 | 5 | 4 | 3,032 | 11 | 2 | 1 | 238 |
| `image_and_text` | cold | 5 | 1,617,083 | 8 | 4 | 151 | 6 | 2 | 4 | 20 |
| `image_and_text` | warm | 5 | 1,617,083 | 5 | 4 | 151 | 6 | 2 | 4 | 20 |
| `extract_10` | cold | 5 | 2,988 | 58 | 11 | 16 | 1 | 0 | 0 | 0 |
| `extract_10` | warm | 5 | 2,988 | 45 | 1 | 16 | 1 | 0 | 0 | 0 |
| `extract_50` | cold | 5 | 2,988 | 258 | 51 | 16 | 1 | 0 | 0 | 0 |
| `extract_50` | warm | 5 | 2,988 | 205 | 1 | 16 | 1 | 0 | 0 | 0 |
| `extract_100` | cold | 5 | 2,988 | 508 | 101 | 16 | 1 | 0 | 0 | 0 |
| `extract_100` | warm | 5 | 2,988 | 405 | 1 | 16 | 1 | 0 | 0 | 0 |
| `merge_10` | cold | 5 | 120,467 | 177 | 59 | 137 | 11 | 1 | 0 | 0 |
| `merge_10` | warm | 5 | 120,467 | 176 | 59 | 137 | 11 | 1 | 0 | 0 |
| `merge_100` | cold | 5 | 365,027 | 1,707 | 599 | 1,307 | 101 | 1 | 0 | 0 |
| `merge_100` | warm | 5 | 365,027 | 1,706 | 599 | 1,307 | 101 | 1 | 0 | 0 |
| `worker` | cold | 1 | 1,023,256 | 8 | 4 | 3,032 | 11 | 2 | 1 | 238 |
| `worker` | warm | 49 | 1,023,259 (1,023,256 to 1,023,259) | 5 | 4 | 3,032 | 11 | 2 | 1 | 238 |

| `worker` | Last run | Growth since run 2 |
| --- | ---: | ---: |
| Peak memory | 177.1 MiB | 43.4 MiB |
| Memory in use | 170.4 MiB | 37.2 MiB |

## Cache retention

[Worker controls](basic.md#manage-caches-in-a-worker) affect PyPDFForm's process-wide caches. Their keys include the bytes themselves, so neither dropping a wrapper nor changing its stream removes old entries.

The caches share a budget of 32 MiB of estimated data, and each function keeps at most eight results. Each live wrapper can also hold its last unencrypted output outside that budget. The process tracks these outputs by weak reference, so clearing or disabling caches releases them without keeping any wrapper or output alive.

The [Code Standard](dev_code.md#caching) says which results to cache with `cached` and how the cache estimates their size.

Page extraction applies the eight-result limit to groups keyed by source PDF and registered resource names. The cache charges the source once per group and adds each page as it is built. If another page would put the group over budget, the cache keeps the pages it has and skips caching that page.

[#2245](https://github.com/chinapandaman/PyPDFForm/pull/2245) and [this page at `6025b5df`](https://github.com/chinapandaman/PyPDFForm/blob/6025b5df/docs/dev_benchmark.md#cache-retention) have the measurements behind these choices and an inventory of the cached functions.

## Limitations

* Results from different machines can't be compared.
* The inputs are small to medium. The largest real form has 8 pages, and the generated forms only have text fields.
* Every form that is merged uses the same custom font.
