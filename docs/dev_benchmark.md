# Benchmarks

The benchmarks measure how much time and memory complete workflows take, and what they write. They are run by hand on Linux or macOS, and CI doesn't run them.

## Tasks

| Task | What it does | Input |
| --- | --- | --- |
| `style_fill_write` | Sets the font, font size, and font color of every text field, and fills every text field, checkbox, and dropdown | `scenario/issues/1087.pdf`, with 8 pages and 254 fields |
| `image_and_text` | Fills an image field, the text fields, and the checkboxes | `sample_template_with_image_field.pdf`, with 3 pages and 7 fields |
| `extract_10`, `extract_50`, `extract_100` | Extracts the first page | A generated form with that many pages and 10 text fields per page |
| `merge_10`, `merge_100` | Sets a custom font on every field, then merges the forms | That many generated one-page forms, each with the same 10 field names |
| `worker` | Repeats `style_fill_write` in one process, with new data each time | The same as `style_fill_write` |

The first two inputs are in `pdf_samples/input/`. The generated forms are built with pikepdf rather than PyPDFForm, so a change to PyPDFForm doesn't change them.

Every task opens its inputs, does its work, and writes a file. Importing PyPDFForm isn't timed.

### Cold and warm runs

* A **cold** run is the first run in a new Python process, so PyPDFForm's caches are empty. The operating system may still have the files cached.
* A **warm** run is the second run in that process, with the same inputs and data.

By default, each task except `worker` runs in 5 processes, which gives 5 cold and 5 warm runs. `worker` runs 50 times in one process. Its first run is cold, and the other 49 are warm.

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
* A filled image covers its field's box exactly, isn't turned or mirrored, has the right pixels, and can be seen when Poppler draws the page. Other images are drawn as before.
* An extracted page has no content of the other pages.
* The structure of the PDF is valid.

If a check fails, the benchmark stops, saves no results, and keeps the output.

## Run the benchmarks

Before you run them:

* Run `make check-zlib`, and choose the environment as for [tests](dev_test.md#expected-pdf-environment).
* Install `pdftoppm`, which is part of [Poppler](https://poppler.freedesktop.org/) and is in the development container. Only `image_and_text` needs it.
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
git worktree add ../PyPDFForm-before master
make benchmark ARGS="--source ../PyPDFForm-before --output temp/before.json"
make benchmark ARGS="--output temp/after.json"
make compare-benchmarks BEFORE=temp/before.json AFTER=temp/after.json
git worktree remove ../PyPDFForm-before
```

To compare with a release, use its tag instead of `master`, such as `v7.0.0`. The merge tasks need PyPDFForm 7.0.0 or later.

The comparison stops if the machine, the CPUs the benchmark can use, Python, dependencies, inputs, settings, or tasks are different. The CPUs include container limits on Linux. Otherwise, it shows:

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

### How the budgets were chosen

The budgets leave room for chance. These are the largest increases from measuring the same code several times:

| Measurement | Increase by chance |
| --- | ---: |
| Time of `extract_10` | 13.5% |
| Time of all other tasks | About 4% |
| Peak memory | Less than 1% |
| Counts | None |

* `extract_10` takes less than 0.3 seconds, so its time varies the most. If only its time breaks a budget, run the benchmarks again.
* A slowdown of less than 10% can go unnoticed.

### Break a budget on purpose

A change can be worth breaking a budget. In its pull request:

1. Name each broken budget, the old and new numbers, and why the change is worth it.
2. Add a row to the table below for each broken budget. Include the commits and environment that the comparison prints.

Leave the [baseline](#baseline) as it is. It is a snapshot of one version on one machine, so its rows are never changed one by one. To replace it, measure every task again and update its version, date, and environment too.

Maintainers accept the tradeoff by merging the pull request.

### Accepted tradeoffs

| Pull request | Broken budget | Old and new | Commits | Environment | Why it is worth it |
| --- | --- | --- | --- | --- | --- |
| [#2199](https://github.com/chinapandaman/PyPDFForm/pull/2199) | Fonts of `merge_10`, cold | 11 to 12 | `27dd395e` and `1b898bc8` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | Fields keep their fonts. The font is the forms' `/Helv`, which merging used to drop. |
| [#2199](https://github.com/chinapandaman/PyPDFForm/pull/2199) | Objects of `merge_10`, cold | 137 to 138 | `27dd395e` and `1b898bc8` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | It is the font that the row for fonts describes. |
| [#2199](https://github.com/chinapandaman/PyPDFForm/pull/2199) | Fonts of `merge_10`, warm | 11 to 12 | `27dd395e` and `1b898bc8` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | Fields keep their fonts. The font is the forms' `/Helv`, which merging used to drop. |
| [#2199](https://github.com/chinapandaman/PyPDFForm/pull/2199) | Objects of `merge_10`, warm | 137 to 138 | `27dd395e` and `1b898bc8` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | It is the font that the row for fonts describes. |
| [#2199](https://github.com/chinapandaman/PyPDFForm/pull/2199) | Fonts of `merge_100`, cold | 101 to 102 | `27dd395e` and `1b898bc8` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | Fields keep their fonts. The font is the forms' `/Helv`, which merging used to drop. |
| [#2199](https://github.com/chinapandaman/PyPDFForm/pull/2199) | Objects of `merge_100`, cold | 1,307 to 1,308 | `27dd395e` and `1b898bc8` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | It is the font that the row for fonts describes. |
| [#2199](https://github.com/chinapandaman/PyPDFForm/pull/2199) | Fonts of `merge_100`, warm | 101 to 102 | `27dd395e` and `1b898bc8` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | Fields keep their fonts. The font is the forms' `/Helv`, which merging used to drop. |
| [#2199](https://github.com/chinapandaman/PyPDFForm/pull/2199) | Objects of `merge_100`, warm | 1,307 to 1,308 | `27dd395e` and `1b898bc8` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | It is the font that the row for fonts describes. |
| [#2202](https://github.com/chinapandaman/PyPDFForm/pull/2202) | Output size of `extract_10`, cold | 2,988 to 3,022 | `66a6ed85` and `d010c9c3` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | Fields keep their fonts. The extracted page has a list of them, which adds 34 bytes. |
| [#2202](https://github.com/chinapandaman/PyPDFForm/pull/2202) | Output size of `extract_10`, warm | 2,988 to 3,022 | `66a6ed85` and `d010c9c3` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | Fields keep their fonts. The extracted page has a list of them, which adds 34 bytes. |
| [#2202](https://github.com/chinapandaman/PyPDFForm/pull/2202) | Output size of `extract_50`, cold | 2,988 to 3,022 | `66a6ed85` and `d010c9c3` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | Fields keep their fonts. The extracted page has a list of them, which adds 34 bytes. |
| [#2202](https://github.com/chinapandaman/PyPDFForm/pull/2202) | Output size of `extract_50`, warm | 2,988 to 3,022 | `66a6ed85` and `d010c9c3` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | Fields keep their fonts. The extracted page has a list of them, which adds 34 bytes. |
| [#2202](https://github.com/chinapandaman/PyPDFForm/pull/2202) | Output size of `extract_100`, cold | 2,988 to 3,022 | `66a6ed85` and `d010c9c3` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | Fields keep their fonts. The extracted page has a list of them, which adds 34 bytes. |
| [#2202](https://github.com/chinapandaman/PyPDFForm/pull/2202) | Output size of `extract_100`, warm | 2,988 to 3,022 | `66a6ed85` and `d010c9c3` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | Fields keep their fonts. The extracted page has a list of them, which adds 34 bytes. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Output size of `style_fill_write`, cold | 1,023,256 to 1,212,880 | `135efa32` and `b2c29da6` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | The output is encrypted, and encrypted text is stored as hexadecimal, which doubles its size. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Parses of `style_fill_write`, cold | 8 to 11 | `135efa32` and `b2c29da6` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | The input is encrypted. Opening it decrypts it with pikepdf and reads the decrypted copy, and the small PDF that holds the encryption is read once. Warm runs reuse all three. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Writes of `style_fill_write`, cold | 4 to 6 | `135efa32` and `b2c29da6` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | Opening saves the decrypted copy and the small PDF that holds the encryption. Warm runs reuse both. The output is encrypted in a write that happens anyway. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Objects of `style_fill_write`, cold | 3,032 to 3,033 | `135efa32` and `b2c29da6` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | The encryption dictionary is an object of its own. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Output size of `style_fill_write`, warm | 1,023,256 to 1,212,880 | `135efa32` and `b2c29da6` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | The output is encrypted, and encrypted text is stored as hexadecimal, which doubles its size. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Objects of `style_fill_write`, warm | 3,032 to 3,033 | `135efa32` and `b2c29da6` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | The encryption dictionary is an object of its own. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Output size of `worker`, cold | 1,023,256 to 1,212,880 | `135efa32` and `b2c29da6` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | The output is encrypted, and encrypted text is stored as hexadecimal, which doubles its size. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Parses of `worker`, cold | 8 to 11 | `135efa32` and `b2c29da6` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | The input is encrypted. Opening it decrypts it with pikepdf and reads the decrypted copy, and the small PDF that holds the encryption is read once. Warm runs reuse all three. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Writes of `worker`, cold | 4 to 6 | `135efa32` and `b2c29da6` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | Opening saves the decrypted copy and the small PDF that holds the encryption. Warm runs reuse both. The output is encrypted in a write that happens anyway. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Objects of `worker`, cold | 3,032 to 3,033 | `135efa32` and `b2c29da6` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | The encryption dictionary is an object of its own. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Output size of `worker`, warm | 1,023,259 to 1,212,883 | `135efa32` and `b2c29da6` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | The output is encrypted, and encrypted text is stored as hexadecimal, which doubles its size. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Objects of `worker`, warm | 3,032 to 3,033 | `135efa32` and `b2c29da6` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | The encryption dictionary is an object of its own. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Memory in use of `worker`, last run | 165.5 MiB to 177.9 MiB | `135efa32` and `b2c29da6` | CPython 3.14.4, Linux-x86_64, AMD EPYC 7571, 2 CPUs (0, 1), no CPU limit, 4,030,054,400 bytes of memory, zlib 1.3.1, qpdf 12.4.2, cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 | Encrypting makes a new copy of every string and stream as it writes them, so each run leaves more objects for Python to free. Memory levels off about 10 MiB higher after a few runs and then stays flat, so it isn't a leak. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Time of `style_fill_write`, cold | 0.624 s to 0.691 s | `6cc78524` and `f5601c61` | CPython 3.14.11, Darwin-arm64, Apple M4, 10 CPUs, no CPU limit, 25,769,803,776 bytes of memory, zlib 1.2.12, qpdf 12.4.2, cryptography 51.0.1, fonttools 4.69.1, pikepdf 10.18.4, pillow 13.0.0, pypdf 7.3.1, reportlab 5.1.3 | The input is encrypted. Opening it decrypts it with pikepdf and reads the decrypted copy, and the output is encrypted as it is written, which added 7.6%. The changes before it, each within its budget, added 2.5%. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Peak memory of `style_fill_write`, cold | 113.5 MiB to 119.4 MiB | `6cc78524` and `f5601c61` | CPython 3.14.11, Darwin-arm64, Apple M4, 10 CPUs, no CPU limit, 25,769,803,776 bytes of memory, zlib 1.2.12, qpdf 12.4.2, cryptography 51.0.1, fonttools 4.69.1, pikepdf 10.18.4, pillow 13.0.0, pypdf 7.3.1, reportlab 5.1.3 | Opening the encrypted input decrypts it into a second copy, and encrypting the output makes a new copy of every string and stream as it writes them. |
| [#2224](https://github.com/chinapandaman/PyPDFForm/pull/2224) | Peak memory of `worker`, last run | 124.9 MiB to 133.2 MiB | `6cc78524` and `f5601c61` | CPython 3.14.11, Darwin-arm64, Apple M4, 10 CPUs, no CPU limit, 25,769,803,776 bytes of memory, zlib 1.2.12, qpdf 12.4.2, cryptography 51.0.1, fonttools 4.69.1, pikepdf 10.18.4, pillow 13.0.0, pypdf 7.3.1, reportlab 5.1.3 | It is the memory that the row for memory in use of `worker` describes, measured as peak memory, since memory in use is only measured on Linux. |

## Baseline

These are the results for PyPDFForm 7.0.0 at [`619e54a3`](https://github.com/chinapandaman/PyPDFForm/commit/619e54a3435c66dbddc7612e3f9cc2b0508130fe), measured on December 3, 2026. They took about 9 minutes. Time and memory are the median run, and the rest is the highest run. The range follows when the runs differ.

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

The main results are:

* **Counts are steady.** Parses, writes, objects, and resources were the same in every run of a task. Output size was too, except in `worker`, whose data changes.
* **Time varies, and peak memory hardly does.** Except in `worker`, the time of a task varied by 3% to 12% of its median, and its peak memory by less than 1%. In an earlier run of the benchmarks, the time of `image_and_text` varied by 28%.
* **Extraction and merging grow faster than their input.** Ten times as many pages took 22 times as long to extract from, and ten times as many forms took 13 times as long to merge.
* **Extracting one page does work for every page.** A cold `extract_100` parsed PDFs 508 times and wrote 101.
* **The memory of `worker` grew.** The memory in use was 133 MiB after run 2, 161 MiB after run 10, and 170 MiB after run 50. The results don't show whether it would stop.

## Cache retention

[Worker controls](basic.md#manage-caches-in-a-worker) affect the following process-wide caches. Their keys include the bytes themselves. Neither dropping a wrapper nor changing its stream removes old entries.

For the inventory measured at `9c9c3ae7`, start with empty caches and open `sample_template.pdf` encrypted with the default `with_encryption` test helper. Register `LiberationSerif-Regular.ttf` as `custom`, set it on `test` and fill that field with `sample`. Draw `small_icon.png` at (100, 100) on page 1, 48 points square, rotated 90 degrees. Enable `need_appearances`, read the form and read its first extracted page. Finally open and read `versions/1.2.pdf`. Drop the wrappers and collect cycles.

The byte columns count byte strings and open buffers once per row, assigning shared data to keys first. For example, a version string adds no binary data, but its key holds the PDF. Rows can share data. Together the caches held 5,572,597 distinct bytes of binary data and charged 10,725,103 bytes to the budget.

| Operation | Key | Result | Key bytes | Additional result bytes |
| --- | --- | --- | ---: | ---: |
| `load_form` | Original PDF | Prepared PDF, original encrypted bytes when needed, encryption PDF | 1,372,682 | 616,368 |
| `_build_widget_cache` | PDF and naming mode | Widget prototypes with field data, positions and types | 2,092,278 | 6 |
| `get_required_version` | PDF | Required version or None | 627,331 | 0 |
| `get_catalog_version` | PDF | Catalog version or None | 627,331 | 0 |
| `sync_plain_fields` | PDF entering field synchronization | Synchronized PDF | Added after the inventory | Added after the inventory |
| `appearance_streams_handler` | PDF and appearance setting | Output PDF | 862,447 | 862,580 |
| `_read_encryption` | Encryption PDF | Reader with its buffer and encryption state | 1,190 | 1,430 |
| `PdfWrapper.pages` | Source PDF and registered resource names | Map from page index to extracted PDF | 724,032 | 131,672 |
| `validate_font` | Font name and bytes | Validity | 146,324 | 0 |
| `_get_base_font_name` | Font bytes | Font name | 146,324 | 0 |
| `_compress_ttf` | Font bytes | Compressed font | 146,324 | 93,175 |
| `_get_watermark_with_font` | Font bytes | Watermark PDF | 146,324 | 29,512 |
| `add_font_metrics` | PDF and pairs of font names and bytes | PDF with metrics | 1,002,028 | 862,447 |
| `rotate_image` | Image and rotation | Encoded image | 1,474 | 1,436 |
| `_get_image_reader` | Image | Reader, input buffer, pixels and any alpha channel | 1,436 | 11,362 |

The totals above predate `sync_plain_fields`. To keep one-off outputs from evicting the template, the cache remembers only the hashes of up to eight first requests for field synchronization. A second request while its hash is present can store the input and output under the shared budget. A hash collision can cause earlier storage. Reuse always requires matching PDF bytes. Clearing or disabling the cache also discards the hashes.

Use `cached` in `lib/cache.py` only for results whose data won't grow after insertion. The cache charges the estimated size of each key and result together. It counts Python objects reachable through the garbage collector once per entry, including nested containers, and allows for in-memory streams and four bytes per Pillow pixel. An object shared by entries is charged in each. Python object sizes vary by interpreter. The estimate excludes shared code, cache bookkeeping and other allocations by native libraries. It doesn't bound process memory.

Each function can keep eight results. For page extraction the limit applies to groups keyed by source PDF and registered resource names. The cache charges the source once per group and adds each page's index and bytes when built. If another page would put the group over budget, it keeps the pages it has and skips caching that page. The page list owns its splitter and built wrappers. A wrapper owns its widget copies, font registrations and current PDF. The default field flags and error class caches only hold code and configuration. None of those are part of the shared data budget.

### Choosing the budget

At `3466a9d6`, ten distinct image fills in one process retained 114.4 MiB of byte data after the last job. The image reader held 7.4 MiB, loaded forms held 68.8 MiB and widget keys held another 38.2 MiB. Clearing between jobs released all of it, but also lost reuse of the same image. A shared 32 MiB limit preserved image reuse with less retained data than 64 MiB. These timings come from one process per policy and small differences can be noise.

| Policy | Peak process memory | Retained byte data after job 10 | Median open, fill and read |
| --- | ---: | ---: | ---: |
| Eight entries per function | 290.8 MiB | 114.4 MiB | 0.709 s |
| Clear after each document | 182.5 MiB | 0 MiB | 0.712 s |
| Simulated 64 MiB | 226.0 MiB | 43.7 MiB | 0.677 s |
| Simulated 32 MiB | 204.5 MiB | 25.6 MiB | 0.667 s |
| Implemented 32 MiB | 206.3 MiB | 17.0 MiB | 0.730 s |

To repeat the workload, use `scripts/benchmark.py`'s `IMAGE_FORM`, `IMAGE` and `get_fill_data`. For each turn from 0 through 9, use pikepdf to add a stream containing `random.Random(turn).randbytes(8 * 1024**2)` as `/Payload` on the catalog and save with `deterministic_id=True`. Open the resulting 8.6 MiB PDF, fill the same fields as `image_and_text` with that turn's data, call `read()` and drop the wrapper, input and output. Collect cycles between jobs. Record the process high-water mark separately from the sum of lengths of distinct byte strings and open `BytesIO` buffers reachable from cache keys and values. Count each object once by identity across caches. Buffers can share storage. The simulations charged this byte data per entry and evicted by least recent use. Clearing after each document approximated a cache scoped to one job.

The implementation also charges object sizes and pixels. After every job the cache held 17.0 MiB of byte data and charged 24.9 MiB. Clearing brought the charge to zero. Process memory was still 125.5 MiB after collection.

The default benchmarks of `9c9c3ae7` against `3466a9d6` met every budget. The 50-job `worker` finished with 166.9 MiB in use, down from 179.5 MiB. Its peak fell from 188.5 to 171.7 MiB. Peak memory for warm `style_fill_write` rose from 144.3 to 150.0 MiB (+4.0%). Output sizes, parse and write counts, and object and resource counts stayed the same.

Measured on Linux x86-64, AMD EPYC 7571, 2 CPUs, 3.8 GiB RAM, CPython 3.14.4, zlib 1.3.1, qpdf 12.4.2, cryptography 51.0.1, fonttools 4.69.1, pikepdf 10.18.4, Pillow 13.0.0, pypdf 7.3.1 and ReportLab 5.1.3.

### Repeated splits

A full pass over nine pages used to evict the first page before the next pass. At `9c9c3ae7`, four full passes over a 20-page form built 20 pages every time. Grouping pages by source reduced the builds on each repeat to zero, as on `3466a9d6`. The median of the three repeats was 0.725 s before grouping and 0.588 s after, compared with 0.573 s on `3466a9d6`.

To repeat, use `build_form` from `scripts/benchmark.py` with the label `extract`, 20 pages and `extract_field_name`. Start a fresh process for each revision. On each pass open the same bytes in a new wrapper, iterate over `pages` and call `read()` on each page. Count `PageSplitter.get_page_stream` calls.

For a 12-page form with a 4 MiB `/Payload` added as above with seed 0, fill `page_1_field_0` with `updated` and call `read()` before each split. After the first pass, the page cache charged 28.24 MiB for the last seven pages before grouping and 4.07 MiB for all twelve after grouping. The original form and widget entries still left their own caches when the eighth extracted page was opened. As on `3466a9d6`, opening the template again required loading it again.

### Repeated reads of a large form

A fixed budget limits data kept between operations. It can increase both time and peak memory during repeated reads of a live wrapper. An appearance entry needs room for the input and the generated PDF together. Two distinct PDFs of about 16 MiB each can already exceed the budget. A result that shares the input bytes can fit at larger input sizes.

For each row, start a fresh process, add a `/Payload` to `sample_template.pdf` as above with seed 0, and open the saved bytes with `need_appearances=True` and `generate_appearance_streams=True`. Fill `test` with `filled` once. Time four calls to `read()` on that wrapper, dropping each output before the next call. Peak memory includes setup. Each row is one run, so the timings are approximate.

| Payload | Revision | Appearance result cached | First read | Median of next three | Peak process memory |
| --- | --- | --- | ---: | ---: | ---: |
| 15 MiB | `3466a9d6` | Yes | 0.293 s | 0.105 s | 272.0 MiB |
| 15 MiB | 32 MiB budget | Yes | 0.288 s | 0.119 s | 272.0 MiB |
| 20 MiB | `3466a9d6` | Yes | 0.322 s | 0.117 s | 338.1 MiB |
| 20 MiB | 32 MiB budget | No | 0.336 s | 0.292 s | 508.7 MiB |

At 15 MiB the appearance entry cost 31.2 MiB. At 20 MiB every read generated appearances again. The cache still held the widget entry, charged at 20.6 MiB. All four reads of each form produced identical bytes within the run, and the filled value survived reopening.

## Limitations

* Results from different machines can't be compared.
* The inputs are small to medium. The largest real form has 8 pages, and the generated forms only have text fields.
* Every form that is merged uses the same custom font.
