# PyPDFForm Source Restructure Plan

**Date:** December 25, 2026, America/Chicago

**Tracking issue:** [#2372](https://github.com/chinapandaman/PyPDFForm/issues/2372)

**Evidence baseline:** Commit `eaacac0d4b026d904418ed24adf2aa7780d492ef`, package version `7.3.0`

**Deliverable:** A [Code Standard](../docs/dev_code.md) in the Developer Guide, and the source code moved to it in eight phases, one pull request each. Completed phases record their implementation and validation below.

The issue holds the design: the baseline, the target layout, where each of today's modules goes, the rules, and the phases. This file tracks the maintainer's decisions and the evidence for each phase. When a phase changes this file, update the issue body to match after its pull request merges, and post a "Progress after #N" comment on the issue.

## How to use this file

Each phase's pull request updates that phase's entry in the style of the [test suite restructure plan](2026-11-26-PyPDFForm-Test-Suite-Restructure-Plan.md). It sets **Completed**, **Confirmed policy and scope**, **Validation**, and **Remaining limitations**, and adds one bullet per maintainer review round. Confirm the decisions a phase needs, one at a time, before it starts, and record the outcome in the decision table.

No phase changes the public API, removes a test, changes a test ID, or regenerates an expected PDF. Each phase keeps 100% statement coverage and stays within the [benchmark budgets](../docs/dev_benchmark.md#budgets).

## Baseline

Measured at the baseline commit on Linux x86_64 with `./venv`, Python 3.14.4, and standard zlib. The issue has the full baseline.

- 77 modules and 32,320 lines, 46% of them docstrings. 12 modules have over 1,000 lines, and none has 800 to 1,000. `PdfWrapper` has 2,425 lines, and its 23 public members 1,025, 602 of them docstrings.
- Of the 319 imports between modules of `PyPDFForm/lib`, 6 go the wrong way when each module is assigned whole to its layer. Counting deferred and `TYPE_CHECKING` imports, 12 modules form one cycle. import-linter 2.18 analyzed 81 files in 0.31 s and reported that removing 4 imports would break the cycle.
- Ruff's `UP` rules report 819 findings in `PyPDFForm/` and 115 in tests and scripts.
- Tests and scripts import 37 internal modules and patch 19 internal names by their paths.

## Decisions

| # | Decision | Recommendation | Status | Needed by |
| --- | --- | --- | --- | --- |
| 1 | Public API | The names in `PyPDFForm.__all__` and `__version__`, what the User Guide documents about them, and the `pypdfform` command. Everything in `PyPDFForm.lib` and `PyPDFForm.cli` is internal and may move without compatibility shims. | Confirmed December 25, 2026. The rejected options were keeping the old module paths of the public classes until the next major release, and treating every module path as public. | All phases |
| 2 | Layout | Layers in `_lib/`, each importing only from earlier ones: `core/`, `backends/`, `model/`, `pdf/`, `appearance/`, `operations/` named after User Guide topics, and `wrapper/`. No cycles inside a layer. | Confirmed December 25, 2026. The rejected options were one package per User Guide topic with its own PDF and backend code, and keeping `lib/` flat while splitting only the oversized modules. | P0 |
| 3 | Package names | `PyPDFForm/_lib/` and `PyPDFForm/_cli/`. The entry point becomes `PyPDFForm._cli.entry:main`. | Confirmed December 25, 2026. The rejected options were keeping `lib/` and `cli/`, and putting the layers directly in `PyPDFForm/`. | P2 |
| 4 | Enforcement | import-linter in the `dev` extra, with its contracts in `pyproject.toml`, run by `make linting` and the Linting workflow: an `exhaustive` layers contract, no cycles inside each layer, and `_lib` never importing `_cli` | Confirmed December 25, 2026. The rejected options were a script of our own that reads the syntax trees, and documenting the rules only. | P2 |
| 5 | Module size | 800 lines as pylint counts them, with `max-module-lines = 800` and no exemptions. Functions keep pylint's limits and SonarQube's cognitive complexity limit of 15. | Confirmed December 25, 2026. The rejected options were 500 lines, and keeping 1,500. | P7 |
| 6 | `PdfWrapper` | `WrapperCore` with the state, copying, rollback, staging, and output, one class per User Guide topic subclassing it, and `PdfWrapper` combining them. Operations never receive the wrapper. | Confirmed December 25, 2026, on the condition that using `PdfWrapper` doesn't change: only introspection changes. The rejected options were one thin class delegating to a separate document object, which doesn't fit in 800 lines, and exempting `wrapper/` from the limit. | P7 |
| 7 | Code Standard page | `docs/dev_code.md`, right after Pull Request Requirements, with the linter and docstring rules from `dev_changes.md`, "Checking types", the ownership rules from "Backend adapters", and "Backend errors" from `dev_internals.md`, the `cached` rule from `dev_benchmark.md`, and the rules of [#2343](https://github.com/chinapandaman/PyPDFForm/issues/2343) and [#2188](https://github.com/chinapandaman/PyPDFForm/pull/2188). The design of parts of the library stays in `dev_internals.md`, and the archived plans keep their links. | Confirmed December 25, 2026. The rejected options were a page with only the new rules, linking to the others, and adding the rules to `dev_changes.md`. | P0 |
| 8 | Annotation style | All of Ruff's `UP` rules except `UP042`, fixed in one mechanical pull request: built-in generics, `X \| None`, `collections.abc`, and no coding declaration | Confirmed December 25, 2026. `UP042` would change how `PdfVersion` and `DocumentEvent` print in CLI options. The rejected options were choosing the style without checking it, and allowing both styles. On December 26, 2026, the maintainer added that docstrings write types the same way, fixed in the same pull request. The recommendation had been a follow-up pull request. | P1 |
| 9 | Phases | P0 plan and standard, P1 pyupgrade, P2 packages and layers with every module moved whole, P3 core and model, P4 backends and appearance, P5 PDF structure, P6 operations, P7 wrapper and limits | Confirmed December 25, 2026. The rejected options were moving and splitting each area in one pull request, and one pull request on a feature branch. | All phases |
| 10 | Tracking | One issue with the design and the phases as checkboxes, and this file. P0 to P6 say `Refs #2372`, and P7 `Closes #2372`. | Confirmed December 25, 2026, and the issue was created as [#2372](https://github.com/chinapandaman/PyPDFForm/issues/2372). The rejected options were one issue per phase, and this file without an issue. | P0 |
| 11 | Releases | Release v8.0.0 before P2, then release as usual | The maintainer chose another option on December 25, 2026: v8.0.0, with the breaking change of [#2365](https://github.com/chinapandaman/PyPDFForm/pull/2365), waits until P7 is merged, and there are no releases until then, including bug fixes. The rejected options were the recommendation, and releasing v8.0.0 now and then none from P2 to P7. | All phases |
| 12 | CLI allow-list check | One module, `_cli/internals.py`, imports the allowed internal names, and the other `_cli` modules import them from it. A `forbidden` contract from `_cli` to `_lib`, with `allow_indirect_imports = true` and `allowed_imports` for that module alone, fails every other import from `_cli` into `_lib`. The permission is permanent, so it goes in `allowed_imports`, not in `ignored_imports`, which P7 empties. Adding a name means changing that module's imports, which import names, not modules, and list them in `__all__`. | Confirmed December 25, 2026. Import-linter's contracts match modules, so an allow-list of modules in `ignored_imports` would let any name from them through. The gateway passed the contract with no `ignored_imports`, and an unlisted name, an absolute import, and an import inside a function each broke it. The rejected options were a script of our own that reads the imports of `_cli`, run by `make linting`, and a custom import-linter contract type, whose parsing of import lines is fragile. | P2 |

These were stated before the decisions above and not objected to:

- Each phase keeps every expected PDF byte for byte, 100% coverage, and the benchmark budgets.
- P3 also moves PDF names into `core/pdf_names.py` and each constant that one module uses into that module, since 89 of the 189 constants in `constants.py` have one user. This follows the rule for constants in the Code Standard.

## Phases

### P0 — Plan and Code Standard

- [x] **Work:** Add this file and `docs/dev_code.md`, right after `dev_changes.md` in the navigation. Move in the linter and docstring rules from `dev_changes.md`, "Checking types", the introduction and bullets of "Backend adapters", and "Backend errors" from `dev_internals.md`, and the `cached` paragraph from `dev_benchmark.md`. Keep the old headings of "Backend adapters" and "Checking types", with links to the new places, since archived plans link to them. Write down the deferred import rule of #2343 and the public dispatch rule of #2188. Mark what doesn't apply yet in a note at the top of the page.
- **Done when:** `mkdocs build --strict` passes, and the moved text reads as before, except for links that now cross pages. No code changes.
- **Basis and dependencies:** Decisions 1 to 8, and 12.
- **Completed:** December 25, 2026, in [#2373](https://github.com/chinapandaman/PyPDFForm/pull/2373). `docs/dev_code.md` has the sections Public API, Package layout with Backends, Imports, Size, PdfWrapper, Docstrings and naming, Typing with Annotations and Checking types, Errors with Backend errors, Caching, and Checks. Its note lists the rules that don't apply yet: the layout and import check, the annotation style and coding declarations, the size limit and its two exemptions, the `PdfWrapper` split, and the rule for constants. The moved text keeps today's paths, such as `lib/pypdf_adapter.py`, and P2 updates them. In `dev_internals.md`, "Backend adapters" and "Checking types" keep their headings, each with one sentence that links to the Code Standard, and "Generated appearances" stays under "Backend adapters". The introduction links to the Code Standard. `dev_changes.md` and `dev_benchmark.md` link to the moved text.
- **Validation:** `mkdocs build --strict` passed. A script resolved every link with an anchor in `dev_code.md`, `dev_changes.md`, `dev_internals.md`, and `dev_benchmark.md`, and every link from `ai_agent_archive/` to the Developer Guide, against the built site, and none was missing. `git diff --check` passed. No code changed, so the tests, linters, and benchmarks didn't run.
- **Review follow-up:** Review of `fcc0c073` found four gaps, fixed in `31900b80`.
  - **Archived links (P0).** Three links in the October 10 action plan and one in the image field filling plan pointed to the removed `#checking-types` and `#backend-adapters` headings in `dev_internals.md`, which the strict build doesn't check. Both headings stay, with links to the Code Standard, and a validation rule covers later phases.
  - **Expected PDF comparison (all phases).** The maintainer showed that `--regenerate-dir` without `--regenerate=1` writes nothing, so two empty directories compared equal. Two runs with `--regenerate=1` on `test_uncheck_checkbox` and `test_blank_page` each wrote only the checkbox PDF, the same bytes both times, since the other output is timestamped. The rule now names both options, fresh directories, and passing runs.
  - **Other consumers of the packages (P2).** `scripts/diff_widget.py` imports `PyPDFForm.lib`, and the CLI test example in `docs/dev_test.md` imports `PyPDFForm.cli.root`. A search found 166 such references in 64 files, including module names in strings and docstrings. P2 lists them and ends only when the search finds none outside the archive.
  - **Builder defaults (P3).** All six `Fields` classes bind their builder as the default of `_widget_class`, their seventh parameter, so moving the builders alone would make `model/` import `operations/`, and removing the parameter would shift `width` and `size`. P3 moves the lookup too and keeps the public parameters' positions.
- **Review follow-up:** Review of `d9e6a422` found two gaps in the import checks, fixed in `f184fbe3`.
  - **CLI allow-list (P2).** In the maintainer's reproduction with import-linter 2.18, `ignore_imports` rejected an entry that named a function, and an entry for its module let an unlisted name from that module through. A scratch package reproduced both. The Code Standard now says `make linting` checks the list name by name, and decision 12, still open, chooses how. With the recommended gateway module, a `forbidden` contract stayed kept for names imported through it, and broke for an unlisted name imported directly, an absolute module import, and an import inside a function. P2 must show that an unlisted name from a module the list already uses fails `make linting`. The same runs showed that 2.18 deprecates `ignore_imports` for `ignored_imports`, so the plan uses the new name.
  - **Relative imports (all phases).** Import-linter sees the same dependency for an import written either way, so the Code Standard scopes its check to the layer and cycle rules and leaves relative imports to review. Every import inside the package was already relative: 361 relative, none absolute.
- **Review follow-up:** Review of `54082441` found one conflict, fixed in `16e61041`.
  - **Gateway permission (P2, P7).** With decision 12's recommendation, P7's emptying of `ignored_imports` would break the contract at `_cli/internals.py` itself. The maintainer reproduced this with import-linter 2.18 and checked the fix. A scratch package showed the same: with no exceptions, the contract broke at the gateway. With the gateway's imports in `allowed_imports` and no `ignored_imports`, it stayed kept, including for a nested `_lib` module. It still broke for an unlisted name from the same module, an absolute import, and an import inside a function. The recommendation now uses `allowed_imports`, and P2 keeps `ignored_imports` for temporary exceptions.

### P1 — pyupgrade

- [x] **Work:** Select all `UP` rules except `UP042` in `pyproject.toml`, and apply Ruff's fixes across the repository. Fix the `UP035` findings, which Ruff can't fix itself, by hand. Write the types in docstrings the same way, and say so in the Code Standard.
- **Done when:** `ruff check .` passes, and the diff has nothing but those fixes and the same changes to the types in docstrings. `make test-all` and `make linting` pass.
- **Basis and dependencies:** Decision 8. Requires P0. Remove the annotation line from the note in the Code Standard.
- **Completed:** December 26, 2026, in [#2374](https://github.com/chinapandaman/PyPDFForm/pull/2374). `pyproject.toml` selects `UP` instead of `UP007` and ignores `UP042`, with a comment that says why. Ruff's safe fixes resolved all 932 findings: 437 `UP006`, 223 `UP045`, 190 `UP009`, 74 `UP035`, 4 `UP015`, 2 `UP033`, 1 `UP012`, and 1 `UP034`. None needed a hand fix. The 59 `UP035` findings without a fix were imports of `List`, `Dict`, `Tuple`, `Type`, `Set`, and `FrozenSet`, which the `UP006` fixes left unused, so `F401` removed them. `make format-code` reflowed 106 files and sorted the changed imports. In `middleware/dropdown.py` and `widgets/signature.py`, which postpone annotations, `Sequence` and `Callable` now come from `collections.abc`, which `TC003` doesn't exempt as it does `typing`, so Ruff's own fix moved them into `TYPE_CHECKING` blocks. Both are used only in annotations. A script then rewrote the types in 243 docstrings in 36 modules, such as `Optional[Dict[str, List[str]]]` to `dict[str, list[str]] | None`. It changed only subscripted names, so prose such as "Type 3 fonts" stayed. The Code Standard says that docstrings write types as annotations do, and its note no longer lists the annotation style.
- **Confirmed policy and scope:** Decision 8, with the docstring types the maintainer added to it on December 26, 2026. The pull request also made the two fixes to this file that the maintainer approved after #2373: the issue body now follows this file, and P2 and P3 remove their lines from the Code Standard's note.
- **Validation:** `make check-zlib` reported standard zlib. `ruff check .` and `ruff format --check .` passed, and `master` was already formatted with Ruff 0.17.8. A script compared the syntax trees of the 190 changed Python files after removing annotations, imports, `TYPE_CHECKING` blocks, and docstrings: 182 were identical, and the other 8 differed only by the `UP015`, `UP012`, and `UP033` fixes and by module-level type aliases that only annotations use. `make linting` passed, with pylint at 10.00/10 and no Pyright errors. `make test-all` passed 3,849 tests with 100% of 8,922 statements in 15 minutes on 2 CPUs. `PYTHONPATH=. pytest --collect-only -q` listed the same 3,849 IDs in a worktree of `master` and on the branch. No PDF changed, and `--regenerate=1` runs into new empty directories passed 193 tests on both and wrote the same 184 files, byte for byte. The benchmarks of `6ca99bc2` and `e9d4f3e9`, measured one after the other on Linux x86_64 with 2 CPUs, met every budget: all 48 results with several runs were within variation, and the single-process `worker` results moved by at most 1.4%. `mkdocs build --strict` and `git diff --check` passed. After the docstring rewrite, no docstring in the repository has a subscripted typing name, the syntax trees of the 36 modules are identical once docstrings are blanked, and no CLI docstring changed, so `--help` output is the same. The docs render no docstrings. `make linting` and `make test-all` passed again, with the same 3,849 tests and 100% coverage.
- **Remaining limitations:** No check keeps docstring types in this style, since Ruff doesn't read docstrings. Selecting the whole `UP` prefix, as the configuration does for other rule families, means a newer Ruff below 1.0 can add `UP` rules that report new findings.

### P2 — Packages and layers

- [ ] **Work:** Rename `lib` to `_lib` and `cli` to `_cli`, and move each module whole into its layer, as the issue's table shows. Add `import-linter` to the `dev` extra, with the contracts and `ignored_imports` for the imports that go the wrong way or close a cycle inside a layer. `ignored_imports` holds only these temporary exceptions, and a permanent permission goes in `allowed_imports`. Add `_cli/internals.py` with the 8 internal names the CLI uses today, have the other `_cli` modules import them from it, and add the `forbidden` contract of decision 12. Update the entry point and the paths in `pyproject.toml`, `scripts/check_dist.py`, `scripts/check_types.py`, and `scripts/diff_widget.py`, the module names in strings and docstrings, such as the one `cli/entry.py` imports by name, and the imports and patch targets in tests. Update the CLI test example in `docs/dev_test.md`, which no check runs, and the paths in `docs/dev_code.md` and `docs/dev_internals.md`. Remove the layout and import line from the note in the Code Standard.
- **Done when:** `git diff -M` shows only renames, import lines, and paths. The contracts pass. A wrong-way import added on purpose fails `make linting`, and so does an import into another `_cli` module of a name from a `_lib` module that `_cli/internals.py` already imports from. `make test-all` lists the same test IDs. `git grep -nE 'PyPDFForm[./](lib|cli)\b' -- . ':!ai_agent_archive'` finds nothing, and `scripts/diff_widget.py` runs on two expected PDFs.
- **Basis and dependencies:** Decisions 2, 3, 4, and 12. Requires P1. The issue says `ignore_imports`, which import-linter 2.18 deprecates in favor of `ignored_imports`. `./venv` needs `make build-all` once for the new entry point.

### P3 — Core and model

- [ ] **Work:** Split `core/rules.py` into `core/rules/`, and `core/constants.py` into `core/pdf_names.py`, the remaining shared constants, and the modules that use the others. Remove the constants line from the note in the Code Standard. Move the `*Widget` builders from `model/fields/` into `operations/prepare/`. Each `Fields` class binds its builder as the default of `_widget_class`, which `PdfWrapper._bulk_create_fields` reads, so move the lookup of each field type's builder into `operations/prepare/` too, and `model/fields/` doesn't import the builders.
- **Done when:** Every new module has at most 800 lines, and `ignored_imports` has no entry for these layers. Each `Fields` class takes its public parameters in the same positions and with the same defaults as at the baseline.
- **Basis and dependencies:** Requires P2. Decision 1 makes the parameters' positions public: the User Guide passes some of them by position, and removing `_widget_class`, the seventh parameter, would shift `width`, `size`, and the parameters after them. Confirm how the builder lookup moves before P3 starts.

### P4 — Backends and appearance

- [ ] **Work:** Move appearance generation from `backends/pikepdf.py` into `appearance/generation/`, and TrueType reading and glyph widths from `operations/font.py` and `appearance/unicode_font.py` into `backends/fonttools.py`.
- **Done when:** The 6 wrong-way imports are gone from `ignored_imports`.
- **Basis and dependencies:** Requires P2.

### P5 — PDF structure

- [ ] **Work:** Split `pdf/fields/patterns.py`, `pdf/fields/tree.py`, `pdf/copying/clone.py`, `pdf/utils.py`, `pdf/default_appearance.py`, and `pdf/resources/names.py` as the issue's table shows, and break the cycle. Route the two `PdfWriter()` calls through `backends/pypdf/adapter.py`.
- **Done when:** `ignored_imports` has no cycle entries, and every new module has at most 800 lines.
- **Basis and dependencies:** Requires P2. `ClonePlan` follows the Code Standard's rule for classes that don't fit in one module.

### P6 — Operations

- [ ] **Work:** Split `operations/style.py`, `operations/template.py`, and `operations/output.py` as the issue's table shows.
- **Done when:** Every new module has at most 800 lines, and each User Guide topic has its module.
- **Basis and dependencies:** Requires P2.

### P7 — Wrapper and limits

- [ ] **Work:** Split `PdfWrapper` into `WrapperCore` and the topic classes, and move `PdfArray` and the page classes into `wrapper/array.py`. Set `max-module-lines = 800`, remove both `too-many-lines` exemptions, empty `ignored_imports`, and remove the note from the Code Standard.
- **Done when:** Every check enforces the full Code Standard, and a subclass that overrides a public method, such as `read`, still takes effect in every operation that called it before.
- **Basis and dependencies:** Decisions 5 and 6. Requires P3 to P6. Its merge allows the v8.0.0 release (decision 11).

## Validation rules

- Run `make check-zlib` before using a runner. Use `./venv` with standard zlib, and the development container with zlib-ng.
- In every phase, run `make test-all` with 100% coverage, `make linting`, `mkdocs build --strict`, and `git diff --check -- . ':(exclude)*.pdf'`.
- Show that test IDs are unchanged: `PYTHONPATH=. pytest --collect-only -q` lists the same IDs in a worktree of the base commit and on the branch.
- Show that expected PDFs are unchanged. No PDF in `pdf_samples/` or `docs/` changes. Run `PYTHONPATH=. pytest -n auto -m 'snapshot and not cli_test' --regenerate=1 --regenerate-dir=<dir>` in a worktree of the base commit and on the branch, each with a new empty directory under `temp/`. Both runs must pass, and `diff -r` must find the same files with the same bytes in both directories. Without `--regenerate=1`, `--regenerate-dir` writes nothing. A run also skips each timestamped or encrypted PDF that matches its expected PDF, so for those PDFs, the run passing is the check.
- Compare the benchmarks with `master` for every phase that changes code, and record the result in the pull request.
- Move files in commits of their own, separate from edits, so `git log --follow` and blame keep each file's history.
- Check that every name a test patches is still the name the code calls.
- Update the paths in `docs/dev_internals.md` and `docs/dev_code.md` in the pull request that moves the code they point to.
- `mkdocs build --strict` doesn't check `ai_agent_archive/`. When a phase removes or renames a Developer Guide heading, keep the old heading with a link to the new place, and check that every link from the archive to the Developer Guide still resolves.
