# Pull Request Requirements

When submitting a pull request, follow these guidelines for a smooth review process.

## Code changes

PyPDFForm welcomes contributions from developers of all levels and doesn't enforce strict coding rules.

That said, your PR should follow these conventions:

* Try to submit small, incremental changes. For large changes, request a feature branch in your issue and open your PR against that branch, as they will likely need revision before merging into master.
* Ensure your changes pass all linters. PyPDFForm uses rules from [pylint](https://www.pylint.org/), [ruff](https://docs.astral.sh/ruff/), and [pyright](https://microsoft.github.io/pyright/#/). Run `linting` inside the development container to check. See [checking types](dev_internals.md#checking-types) for the Pyright checks.
* Your changes must pass all tests and have 100% coverage. You can read more about testing [here](dev_test.md).
* If your change affects how PDFs are opened, filled, styled, merged, split, or written, or how caching works, [compare its benchmarks](dev_benchmark.md#when-to-compare) with `master` and put the result in the PR description.
* Update the User Guide when a change affects how users use the Python API or CLI. Keep wording simple and avoid explaining intuitive behavior or internal implementation details. Update affected docstrings in the same style as the rest of the codebase.
* If your change affects queued properties and output, backend adapters, custom fonts, the field graph or copying between documents, follow [Internals](dev_internals.md).

### Line length and naming

`make format-code` formats Python at 88 columns. Pylint and Ruff check for lines over 100 characters. Wrap long docstrings and split long strings at word boundaries, keeping spaces inside the quotes.

Keep the public package name `PyPDFForm` and the spelling of PDF keys in `lib/constants.py`. Case matters for keys such as `/CA` and `/ca`. Limit naming exceptions to the affected declarations. For example, `FontHeadTable.unitsPerEm` matches the attribute supplied by fontTools.

### Size and complexity

Pylint allows up to eight arguments, including up to eight positional arguments, so existing drawing constructors and CLI commands keep their signatures. Functions can use up to 20 local variables for tasks such as tracking field references or laying out text. When a function grows beyond that, look for a step with a clear result, such as finding the fields to remove before editing the PDF.

Classes can have up to 15 instance attributes and must have at least one public method. This allows a clone plan to track related references and a helper to expose a single operation. Four classes have local exceptions:

* `Widget` exposes field properties, geometry and JavaScript events. `PdfWrapper` keeps the document, font registrations and queued changes together for rollback. Both need more attributes.
* `FontHeadTable` describes a fontTools attribute. `_WidgetCopies` holds indexes that the copy finder uses directly. Neither needs a public method.

The module limit is 1,500 lines, including docstrings. Two modules have local exceptions. `wrapper.py` keeps the public operations with their shared state and rollback logic. `field_tree.py` keeps field edits and the matching of inline widget copies together because both depend on object identity.

## Merge process

Your PR will be reviewed before merging into the master branch. If your changes are too extensive for inline comments, you may need to reopen your PR against a new feature branch for revision.

Additionally, your PR must pass these CI checks:

* [Linting](https://github.com/chinapandaman/PyPDFForm/actions/workflows/python-linting.yml) on the source code.
* [Tests](https://github.com/chinapandaman/PyPDFForm/actions/workflows/python-package.yml) will be run on three mainstream operating systems: `ubuntu`, `windows`, and `macos`, and across all Python versions PyPDFForm supports on each OS. The same workflow builds the sdist and wheel and checks them as described in [releasing](dev_release.md#deploy-process).

Once the CI is green and your code looks good, the PR will be merged into the master branch. They will be deployed on the next release.
