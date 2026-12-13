# Pull Request Requirements

When submitting a pull request, follow these guidelines for a smooth review process.

## Code changes

PyPDFForm welcomes contributions from developers of all levels and doesn't enforce strict coding rules.

That said, your PR should follow these conventions:

* Try to submit small, incremental changes. For large changes, request a feature branch in your issue and open your PR against that branch, as they will likely need revision before merging into master.
* Ensure your changes pass all linters. PyPDFForm uses rules from [pylint](https://www.pylint.org/), [ruff](https://docs.astral.sh/ruff/), and [pyright](https://microsoft.github.io/pyright/#/). Run `linting` inside the development container to check.
* Your changes must pass all tests and have 100% coverage. You can read more about testing [here](dev_test.md).
* If your change affects how PDFs are opened, filled, styled, merged, split, or written, or how caching works, [compare its benchmarks](dev_benchmark.md#when-to-compare) with `master` and put the result in the PR description.
* Update the User Guide when a change affects how users use the Python API or CLI. Keep wording simple and avoid explaining intuitive behavior or internal implementation details. Update affected docstrings in the same style as the rest of the codebase.

## Checking types

PyPDFForm uses annotations for internal checks. The installed package has no `py.typed` marker and makes no typing guarantee to callers.

`make linting` runs `pyright .`, which includes [these examples](https://github.com/chinapandaman/PyPDFForm/blob/master/scripts/check_types.py). Use `pyright scripts/check_types.py` for a focused check. Each invalid example names the diagnostic Pyright must report. With `reportUnnecessaryTypeIgnoreComment` enabled, the check fails if Pyright starts accepting one. Keep a valid example alongside it.

For example, a dropdown accepts `("Two", "2")` as a display and export pair. A third item is an error. A field update needs the resolved annotation dictionary. A name or an indirect reference won't do.

For a radio group, `prepare_property` returns one position per option for the widget and a `PropertyUpdate` with one number for the hook. Pyright checks the returned pair and calls to `property_update` with known argument types. The widget rules still validate dynamically assigned values at runtime, and the writer looks up hooks by name.

The files below enable these diagnostics as errors with file-level directives, in addition to the project settings in `pyproject.toml`.

| Files under `PyPDFForm/lib/` | Diagnostics |
| --- | --- |
| `middleware/base.py`, `middleware/checkbox.py`, `middleware/dropdown.py`, `middleware/radio.py`, `middleware/rules.py`, `middleware/signature.py`, `middleware/text.py`, `widgets/dropdown.py`, `hooks.py`, `filler.py`, `egress.py` | `reportArgumentType`, `reportAttributeAccessIssue`, `reportGeneralTypeIssues`, `reportIndexIssue`, `reportOperatorIssue` |
| `patterns.py` | All five except `reportArgumentType` |
| `wrapper.py` | All five except `reportAttributeAccessIssue` |

Some readers in `patterns.py` also work on plain dictionary copies of PDF annotations. The wrapper accesses properties such as `font` only for certain widget types and builds pages dynamically. These paths still need more precise types. The widget rules check values that depend on the PDF at runtime, such as whether a dropdown index exists or two options match the same string.

## Merge process

Your PR will be reviewed before merging into the master branch. If your changes are too extensive for inline comments, you may need to reopen your PR against a new feature branch for revision.

Additionally, your PR must pass these CI checks:

* [Linting](https://github.com/chinapandaman/PyPDFForm/actions/workflows/python-linting.yml) on the source code.
* [Tests](https://github.com/chinapandaman/PyPDFForm/actions/workflows/python-package.yml) will be run on three mainstream operating systems: `ubuntu`, `windows`, and `macos`, and across all Python versions PyPDFForm supports on each OS. The same workflow builds the sdist and wheel and checks them as described in [releasing](dev_release.md#deploy-process).

Once the CI is green and your code looks good, the PR will be merged into the master branch. They will be deployed on the next release.
