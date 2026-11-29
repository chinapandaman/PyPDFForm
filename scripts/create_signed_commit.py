# -*- coding: utf-8 -*-
"""
Commits the changes to tracked files on the current branch through GitHub's API.

The script commits the same changes as `git commit -a`: every tracked file that
differs from HEAD, staged or not. GitHub creates the commit with its
createCommitOnBranch mutation, which signs it so GitHub shows it as verified.
The commit is authored by the owner of the token.

The commit's parent is the local HEAD, so the branch on GitHub must still point
at HEAD; otherwise nothing is committed. The API can't set file modes, so a
change to anything other than a regular, non-executable file is rejected
before anything is committed. If there are no changes, nothing is committed
and the script succeeds. Any failure, including an unexpected API response, a
request error, or a timeout, exits with status 1.

Requires the GITHUB_TOKEN environment variable for authentication.

Usage:
    python scripts/create_signed_commit.py <commit_message>
"""

import base64
import os
import subprocess
import sys

import requests

GRAPHQL_URL = "https://api.github.com/graphql"
REPOSITORY = "chinapandaman/PyPDFForm"
REQUEST_TIMEOUT = 30
REGULAR_FILE_MODE = "100644"
CREATE_COMMIT = """
mutation ($input: CreateCommitOnBranchInput!) {
  createCommitOnBranch(input: $input) {
    commit {
      oid
      url
      signature {
        isValid
      }
    }
  }
}
"""


def git(*args):
    """Returns the stdout of a git command, raising RuntimeError if it fails."""
    try:
        result = subprocess.run(
            ["git", *args], capture_output=True, text=True, check=False
        )
    except OSError as exc:
        message = f"Unable to run git: {exc}"
        raise RuntimeError(message) from exc
    if result.returncode != 0:
        message = f"git {' '.join(args)} failed: {result.stderr.strip()}"
        raise RuntimeError(message)
    return result.stdout


def file_changes():
    """Returns the FileChanges for every tracked file that differs from HEAD."""
    # Each field ends with a NUL, so the last item of the split is empty.
    fields = git("diff", "--raw", "-z", "--no-renames", "HEAD").split("\0")[:-1]
    additions = []
    deletions = []
    for meta, path in zip(fields[0::2], fields[1::2], strict=True):
        old_mode, new_mode, _, _, status = meta.lstrip(":").split(" ")
        if status == "D":
            deletions.append({"path": path})
            continue

        modes = [new_mode] if status == "A" else [old_mode, new_mode]
        if status not in ("A", "M") or any(each != REGULAR_FILE_MODE for each in modes):
            message = (
                f"{path} is not a regular, non-executable file in both HEAD and the "
                "working tree, and GitHub's API can't set file modes. Commit the "
                "change to it in a pull request first."
            )
            raise RuntimeError(message)

        with open(path, "rb") as f:
            contents = base64.b64encode(f.read()).decode("ascii")
        additions.append({"path": path, "contents": contents})

    if not additions and not deletions:
        return None
    return {"additions": additions, "deletions": deletions}


def create_commit(token, branch, head, changes, headline):
    """Creates the commit on GitHub and returns it, raising RuntimeError on failure."""
    variables = {
        "input": {
            "branch": {"repositoryNameWithOwner": REPOSITORY, "branchName": branch},
            "expectedHeadOid": head,
            "fileChanges": changes,
            "message": {"headline": headline},
        }
    }
    try:
        response = requests.post(
            GRAPHQL_URL,
            headers={"Authorization": f"Bearer {token}"},
            json={"query": CREATE_COMMIT, "variables": variables},
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException as exc:
        message = (
            f"Creating the commit failed: {exc}. It may still have been created; "
            f"check {branch} on GitHub before rerunning."
        )
        raise RuntimeError(message) from exc

    try:
        data = response.json()
    except ValueError:
        data = None
    commit = None
    if isinstance(data, dict) and not data.get("errors"):
        result = (data.get("data") or {}).get("createCommitOnBranch") or {}
        commit = result.get("commit")
    if response.status_code != 200 or not isinstance(commit, dict):
        message = (
            "Failed to create the commit. "
            f"Status code: {response.status_code}. {response.text}"
        )
        raise RuntimeError(message)
    return commit


def commit_changes(headline):
    """Commits the changes to tracked files unless there are none."""
    changes = file_changes()
    if changes is None:
        print("No changes to commit.")
        return

    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        message = "GITHUB_TOKEN is not set."
        raise RuntimeError(message)

    branch = git("symbolic-ref", "--quiet", "--short", "HEAD").strip()
    head = git("rev-parse", "HEAD").strip()
    created = create_commit(token, branch, head, changes, headline)
    print(f"Created {created.get('oid')} on {branch}: {created.get('url')}")
    if (created.get("signature") or {}).get("isValid"):
        print("GitHub signed the commit.")
    else:
        print("GitHub did not sign the commit, so it will not show as verified.")


def main():
    """Creates the commit, exiting with status 1 on any failure."""
    if len(sys.argv) != 2:
        print(
            "Usage: python scripts/create_signed_commit.py <commit_message>",
            file=sys.stderr,
        )
        sys.exit(1)

    try:
        commit_changes(sys.argv[1])
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
