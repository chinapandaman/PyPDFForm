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
| Memory after the run | The memory in use when the run ended. It is only measured on Linux. |
| Output size | The size of the output in bytes |
| Parses | How many times pypdf or pikepdf opened a PDF |
| Writes | How many times pypdf, pikepdf, or ReportLab wrote a PDF |
| Objects | The number of PDF objects in the output |
| Fonts, Font files, Images, Form XObjects | How many of each the output has |

### Checks

Each distinct output is reopened and checked outside the measured process, so the checks don't affect the measurements. The checks cover field names, values, and styles, page text, images, and the structure of the PDF. An extracted page must also have no content of the other pages. If a check fails, the benchmark stops, saves no results, and keeps the output.

## Run the benchmarks

Run `make check-zlib` and choose the environment as for [tests](dev_test.md#expected-pdf-environment). Close other programs, then run:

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

## Compare two versions

Measure both versions on the same machine, one right after the other. For example, to compare your branch with `master`:

```shell
git worktree add ../PyPDFForm-before master
make benchmark ARGS="--source ../PyPDFForm-before --output temp/before.json"
make benchmark ARGS="--output temp/after.json"
make compare-benchmarks BEFORE=temp/before.json AFTER=temp/after.json
git worktree remove ../PyPDFForm-before
```

The merge tasks need PyPDFForm 7.0.0 or later.

The comparison stops if the machine, Python, dependencies, inputs, or settings are different. Otherwise, it shows:

* **Time and memory:** every result. A change is `within variation` if the two sets of runs overlap, and `higher` or `lower` if they don't. `worker` has one cold run, so its cold time and memory aren't judged.
* **Everything else:** only what changed.

A few runs can miss each other by chance, so run the benchmarks again before you trust a small change in time or memory. Comparing a version with itself has shown changes of about 1%.

## Baseline

These are the results for PyPDFForm 7.0.0 at [`619e54a3`](https://github.com/chinapandaman/PyPDFForm/commit/619e54a3435c66dbddc7612e3f9cc2b0508130fe), measured on December 3, 2026. They took about 9 minutes. Each value is the median, followed by the range when the runs differ.

| Environment | |
| --- | --- |
| Processor | AMD EPYC 7571, 2 CPUs |
| Memory | 3.8 GiB |
| System | Linux-x86_64 |
| Python | CPython 3.14.4 |
| zlib | zlib 1.3.1 |
| Dependencies | cryptography 50.0.2, fonttools 4.69.1, pikepdf 10.18.3, pillow 13.0.0, pypdf 7.2.0, reportlab 5.1.3 |
| qpdf | 12.4.2 |

| Task | Cache | Runs | Time | Peak memory | Memory after the run |
| --- | --- | ---: | ---: | ---: | ---: |
| `style_fill_write` | cold | 5 | 3.446 s (3.388 s to 3.492 s) | 112.6 MiB (112.4 MiB to 112.7 MiB) | 110.0 MiB (110.0 MiB to 110.1 MiB) |
| `style_fill_write` | warm | 5 | 3.124 s (3.064 s to 3.315 s) | 133.1 MiB (132.9 MiB to 133.1 MiB) | 132.8 MiB (132.7 MiB to 132.8 MiB) |
| `image_and_text` | cold | 5 | 0.650 s (0.644 s to 0.733 s) | 91.3 MiB (91.3 MiB to 91.4 MiB) | 91.3 MiB (91.3 MiB to 91.4 MiB) |
| `image_and_text` | warm | 5 | 0.530 s (0.526 s to 0.672 s) | 98.6 MiB (98.6 MiB to 98.7 MiB) | 98.6 MiB (98.6 MiB to 98.7 MiB) |
| `extract_10` | cold | 5 | 0.281 s (0.273 s to 0.303 s) | 59.3 MiB (59.3 MiB to 59.4 MiB) | 59.3 MiB (59.3 MiB to 59.4 MiB) |
| `extract_10` | warm | 5 | 0.208 s (0.198 s to 0.230 s) | 60.7 MiB | 60.7 MiB |
| `extract_50` | cold | 5 | 2.084 s (2.042 s to 2.202 s) | 86.6 MiB (86.5 MiB to 86.7 MiB) | 86.6 MiB (86.5 MiB to 86.7 MiB) |
| `extract_50` | warm | 5 | 1.123 s (1.113 s to 1.142 s) | 86.6 MiB (86.5 MiB to 86.7 MiB) | 86.6 MiB (86.5 MiB to 86.7 MiB) |
| `extract_100` | cold | 5 | 5.983 s (5.838 s to 6.050 s) | 133.9 MiB (133.8 MiB to 134.0 MiB) | 133.9 MiB (133.8 MiB to 134.0 MiB) |
| `extract_100` | warm | 5 | 2.660 s (2.645 s to 2.702 s) | 133.9 MiB (133.8 MiB to 134.1 MiB) | 133.9 MiB (133.8 MiB to 134.1 MiB) |
| `merge_10` | cold | 5 | 1.143 s (1.136 s to 1.166 s) | 73.6 MiB (73.6 MiB to 73.7 MiB) | 73.6 MiB (73.6 MiB to 73.7 MiB) |
| `merge_10` | warm | 5 | 1.162 s (1.148 s to 1.172 s) | 88.2 MiB (88.1 MiB to 88.3 MiB) | 88.2 MiB (88.1 MiB to 88.3 MiB) |
| `merge_100` | cold | 5 | 14.719 s (14.627 s to 14.807 s) | 184.5 MiB (182.7 MiB to 184.6 MiB) | 184.5 MiB (182.7 MiB to 184.6 MiB) |
| `merge_100` | warm | 5 | 15.289 s (15.084 s to 15.578 s) | 192.6 MiB (192.4 MiB to 193.3 MiB) | 192.6 MiB (192.4 MiB to 193.3 MiB) |
| `worker` | cold | 1 | 3.324 s | 112.8 MiB | 110.1 MiB |
| `worker` | warm | 49 | 3.457 s (3.079 s to 3.843 s) | 163.0 MiB (133.2 MiB to 175.5 MiB) | 161.3 MiB (132.8 MiB to 175.5 MiB) |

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

The main results are:

* **Counts are steady.** Parses, writes, objects, and resources were the same in every run of a task. Output size was too, except in `worker`, whose data changes.
* **Short tasks vary the most.** The time of `image_and_text` varied by 28% of its median, and of `merge_100` by 3%. Except in `worker`, peak memory varied by 1% or less.
* **Extraction and merging grow faster than their input.** Ten times as many pages took 21 times as long to extract from, and ten times as many forms took 13 times as long to merge.
* **Extracting one page does work for every page.** A cold `extract_100` parsed PDFs 508 times and wrote 101.
* **The memory of `worker` grew.** It was 133 MiB after run 2 and 171 MiB after run 50. Most of the growth was in the first 10 runs. The results don't show whether it would stop.

## Limitations

* Results from different machines can't be compared.
* The inputs are small to medium. The largest real form has 8 pages, and the generated forms only have text fields.
* Every form that is merged uses the same custom font until [#2195](https://github.com/chinapandaman/PyPDFForm/issues/2195) is fixed.
* `worker` runs in only one process, so its variation is between runs of that process.
