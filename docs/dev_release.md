# Releasing

Before a minor or major release, [compare the benchmarks](dev_benchmark.md#when-to-compare) of `master` with the previous release.

The PyPDFForm release process involves these initial steps:

1. A [version bump commit](https://github.com/chinapandaman/PyPDFForm/commit/1dbb46f02c62875fe837827e4578b043365c62be) that bumps the version and formats the codebase with [ruff](https://docs.astral.sh/ruff/).
2. A new [GitHub release](https://github.com/chinapandaman/PyPDFForm/releases) with auto-generated changelogs.

These steps trigger the deployment CI.

The [Bump Version](https://github.com/chinapandaman/PyPDFForm/actions/workflows/bump-version.yml) workflow creates the version bump commit through GitHub's API, so it's signed and shows as verified. Its message follows the [commit message format](dev_intro.md#writing-commit-messages), as in `chore(release): bump v7.1.0 to v7.2.0 [skip ci]`.

The [Create Release](https://github.com/chinapandaman/PyPDFForm/actions/workflows/create-release.yml) workflow releases the exact commit it runs on:

* The commit must be on `master`, and its version must be the next patch, minor, or major version after the latest tag.
* It first runs the [Tests](https://github.com/chinapandaman/PyPDFForm/actions/workflows/python-package.yml) and [Linting](https://github.com/chinapandaman/PyPDFForm/actions/workflows/python-linting.yml) workflows on that commit, and creates nothing if any of their jobs fail. This is the only time they run on it: the version bump commit skips CI when it is pushed, and Deploy doesn't run them again.
* Its Tests run includes the macOS jobs, which pull requests and pushes to `master` [skip for now](dev_changes.md#merge-process). If GitHub cancels a macOS job because no runner picked it up, rerun the failed jobs.
* It creates the version's tag at that commit before the release, and stops if the tag already points at another commit.
* Rerunning it after the release exists creates nothing and succeeds.

## Versioning

PyPDFForm follows [Semantic Versioning](https://semver.org/).

Documentation versioning follows a slightly different strategy, tracking only major and minor versions. For example, a release of `v1.2.3` updates the documentation for `v1.2`, whereas a release of `v1.3.0` creates documentation for `v1.3`.

## Deploy process

A GitHub release triggers the [Deploy](https://github.com/chinapandaman/PyPDFForm/actions/workflows/python-publish.yml) workflow, which runs these steps in order:

1. Build and check the release commit's distribution.
2. Upload it to [PyPI](https://pypi.org/project/PyPDFForm/).
3. Run [Deploy Docs](https://github.com/chinapandaman/PyPDFForm/actions/workflows/deploy-docs.yml), which updates the [doc site](https://chinapandaman.github.io/PyPDFForm/) or creates a new version for minor/major releases.

Deploy doesn't run the test matrix or Linting, since Create Release ran them on the same commit before creating the release. It runs only the distribution job of Tests, which builds the sdist and wheel once and checks them with `scripts/check_dist.py`:

* The file names, package metadata, installed `__version__`, and release tag name the same version.
* Both files contain exactly the expected files from the release commit, byte for byte. Apart from package files and metadata, the sdist only contains `README.md`, `LICENSE`, and `pyproject.toml`. setuptools would also add top-level `tests/test*.py` files, but the tests are in subdirectories of `tests/`, so the sdist has none.
* On the oldest and newest supported Python versions, the wheel is installed into new environments outside the checkout, once without extras and once with the `cli` extra. PyPDFForm must import from the installed wheel rather than the checkout, and a form is created, filled, and reopened. The `pypdfform` command must show installation guidance without the `cli` extra, and create, fill, and inspect a form with it.

Deploy uploads those same files only if the check passes and their SHA-256 checksums match the checked ones. The run summary records the commit and checksums. Deploy Docs runs only after the upload succeeds.

Deploy doesn't update the [Homebrew tap](https://github.com/chinapandaman/homebrew-pypdfform). Its nightly workflow points the formula at the latest release on PyPI once the formula installs and passes its tests, so Homebrew can lag a release by about a day. If Homebrew falls behind, check that workflow's runs.

If the check or upload fails, nothing is uploaded and the docs aren't updated, but the GitHub release and its tag already exist. Rerun the failed jobs if the failure was temporary. Otherwise, fix the problem on `master` and release the next version. If only Deploy Docs fails, the release is already on PyPI. Rerun the failed job, or run Deploy Docs manually once the problem is fixed.

To rehearse a deployment, run the Deploy workflow manually on any branch. It builds and checks the distribution, downloads the checked files and compares their checksums, and skips the upload and Deploy Docs.

To check a distribution locally, commit your changes, since files are compared with `HEAD`, then run:

```shell
rm -rf dist && uv build
python scripts/check_dist.py dist
```

The check uses the Python running the script. Pass `--python` once per version to check others, for example `--python 3.11 --python 3.15`.

## When are releases done?

Release timing depends on changes pending deployment on the master branch. Generally:

* Serious bugs are usually released immediately after they are fixed.
* New features can usually wait and are released on a weekly basis.
* Trivial changes are usually bundled with other changes and can wait indefinitely.
