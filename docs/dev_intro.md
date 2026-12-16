# Developer Intro

PyPDFForm is a project built with Python. This part of the documentation is specifically for those who want to contribute to the project's development.

## Setup

=== "Virtual Environment"
    To get started, create a virtual environment and install the development dependencies using your preferred package manager.

    The command below uses [uv](https://docs.astral.sh/uv/):

    ```shell
    uv pip install -U -r pyproject.toml --all-extras
    ```
=== "Development Container"
    PyPDFForm also offers a development container. It uses the median of the five supported Python versions, currently Python 3.13. To build it, run the following command in the project's root directory:

    ```shell
    docker build -t pypdfform-dev .
    ```

    Once successfully built, you can open a shell inside the container by running:

    ```shell
    docker run -it --rm -p 8000:8000 -p 8080:8080 -v .:/pypdfform pypdfform-dev
    ```

## Running tests

See [testing PyPDFForm with pytest](dev_test.md).

## Creating issues

When creating a GitHub issue, follow these guidelines:

* Give the issue a descriptive title without a prefix, such as `Merging PDFs changes their PDF version to 1.3`.
* The issue description should be as descriptive as possible, preferably with the following:
    * A code snippet related to the issue.
    * A PDF form template used by the code snippet.
    * Screenshots that can help visualize the issue.

## Issue triage

Maintainers, meaning the repository owner and collaborators, triage issues. They decide:

* Whether a report is a confirmed defect, a feature or roadmap request, or needs more information.
* Whether a change to documented Python API or CLI behavior is acceptable, and which [version](dev_release.md#versioning) releases it.
* When an issue is closed. Confirmed defects and roadmap decisions stay open until they are fixed or a maintainer closes them with a reason.

Report vulnerabilities through a security advisory as described in the [security policy](https://github.com/chinapandaman/PyPDFForm/blob/master/SECURITY.md), not in an issue.

When a maintainer needs more information, they ask for it in a comment and add the `awaiting response` label. A nightly job closes a labeled issue once 30 days have passed since the label was added or a maintainer last commented, whichever is later. A comment from anyone else pauses this until a maintainer comments again, and the maintainer removes the label once the issue no longer needs a response. The job closes issues as not planned, with a comment saying the issue was not resolved. Comment with the requested information and a maintainer will reopen it. The job never closes pull requests or issues without the label.

To preview what the job would do without changing anything, run:

```shell
python scripts/close_staled_issues.py
```

## Opening pull requests

Before opening a pull request, create an issue. When opening the pull request, follow these guidelines:

* Name the branch `<type>/<issue number>-<short description>`, such as `fix/2225-keep-pdf-version`, using one of the [commit types](#writing-commit-messages).
* Write the PR title in the [commit message format](#writing-commit-messages). Describe what that PR does, so each PR has its own title even when several PRs resolve one issue.
* The PR description should contain a brief explanation of the changes.
* Link the issue in the PR description. Write `Closes #<issue number>` in the only or last PR for the issue, or `Refs #<issue number>` in a PR that resolves only part of it.

## Writing commit messages

PyPDFForm follows [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/). Every commit message and PR title starts with a line in this format:

```text
<type>(<scope>)!: <description>
```

The scope and `!` are optional. Use one of these types:

| Type | Change |
| --- | --- |
| `feat` | Adds a feature to the Python API or CLI |
| `fix` | Fixes a bug |
| `docs` | Changes only documentation |
| `test` | Changes only tests, test PDFs or benchmarks |
| `refactor` | Changes code without fixing a bug or adding a feature |
| `perf` | Improves performance |
| `build` | Changes packaging or the development container |
| `ci` | Changes GitHub workflows or the scripts they run |
| `chore` | Other maintenance, such as dependency updates and version bumps |
| `style` | Changes formatting only |
| `revert` | Reverts an earlier commit |

* The scope names the affected area, such as `chore(deps): bump astral-sh/uv`.
* The description says what the change does. Write it in the imperative, start it with a lowercase letter and leave out the final period, as in `fix: keep the PDF version when merging PDFs`.
* Add `!` before the colon when the change breaks documented Python API or CLI behavior and needs a major [version](dev_release.md#versioning), as in `feat!: replace PdfArray.merge with merge_forms`.

Merge commits keep the message GitHub gives them. Issues, PRs and commits before #2272 start with `PPF-<issue number>: ` instead.
